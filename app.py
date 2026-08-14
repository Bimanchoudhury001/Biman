from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, session
import pymysql
import json
import threading
import time
import os
import pickle
import random
import io
import base64
import numpy as np
from datetime import datetime, date, timedelta
from werkzeug.security import generate_password_hash, check_password_hash

# --- MATPLOTLIB SETUP FOR FLASK SERVER ---
import matplotlib
matplotlib.use('Agg')  # Non-GUI background chart rendering
import matplotlib.pyplot as plt

app = Flask(__name__)
app.secret_key = "secure_key_gateway"

# =========================================================================
# DATABASE CONNECTOR HELPER
# =========================================================================
def get_db_connection():
    """Establishes and returns a MySQL connection using PyMySQL."""
    return pymysql.connect(
        host='127.0.0.1',
        user='root',
        password='',  # Default WAMP/XAMPP password
        database='txn_monitoring',
        cursorclass=pymysql.cursors.DictCursor
    )

# =========================================================================
# AUTOMATIC DATABASE SETUP & PICKLE INITIALIZER
# =========================================================================
def setup_default_pickles_and_settings():
    """Ensures models folder exists, sets default 3 rule pickles, creates DB tables if missing, cleans up duplicates."""
    if not os.path.exists('models'):
        os.makedirs('models')
    
    # Strictly 3 Default Fraud Rules matching specifications
    sample_rules = {
        'models/rule_1_gst_refund.pkl': {
            'rule_id': 1, 
            'rule_name': 'GST Refund', 
            'category': 'Txn Monitoring',
            'description': 'Flags new accounts (<90 days) receiving "GST" deposits; potentially fake tax refunds.',
            'risk_score': 'MEDIUM',
            'custom_id': 'rule_custom_1',
            'aod_max': 90, 
            'keyword': 'gst', 
            'drcr': 'CR'
        },
        'models/rule_2_high_value.pkl': {
            'rule_id': 2, 
            'rule_name': 'High value credit in new account', 
            'category': 'Txn Monitoring',
            'description': 'Identifies potential smurfing in new accounts (<90 days) with credits over ₹500,000.',
            'risk_score': 'MEDIUM',
            'custom_id': 'rule_custom_2',
            'aod_max': 90, 
            'exclude_keyword': 'premature', 
            'min_cum_credit': 500000.0
        },
        'models/rule_3_new_atm.pkl': {
            'rule_id': 3, 
            'rule_name': 'New account followed by ATM withdrawal', 
            'category': 'Txn Monitoring',
            'description': 'Targets "mule" activity by flagging high-velocity new accounts (<30 days) that rapidly liquidate funds via ATM.',
            'risk_score': 'MEDIUM',
            'custom_id': 'rule_custom_3',
            'aod_max': 30, 
            'min_cum_credit': 500000.0, 
            'min_cum_debit': 400000.0, 
            'channel': 'atm'
        }
    }

    # Clean up duplicate/stale pickle files in models directory
    valid_pkl_paths = set(sample_rules.keys())
    for fname in os.listdir('models'):
        if fname.endswith('.pkl'):
            fpath = os.path.join('models', fname)
            if fpath not in valid_pkl_paths and not fname.startswith('rule_custom_'):
                try:
                    os.remove(fpath)
                except Exception:
                    pass

    # Generate initial pickle files on disk
    for path, data in sample_rules.items():
        with open(path, 'wb') as f:
            pickle.dump(data, f)

    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        # Build schema tables if missing
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INT AUTO_INCREMENT PRIMARY KEY,
                user_name VARCHAR(100) UNIQUE NOT NULL,
                password VARCHAR(255) NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS system_settings (
                id INT AUTO_INCREMENT PRIMARY KEY,
                setting_name VARCHAR(50) UNIQUE NOT NULL,
                status VARCHAR(20) NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS rules (
                rule_id INT AUTO_INCREMENT PRIMARY KEY,
                rule_name VARCHAR(150) UNIQUE NOT NULL,
                rule_data TEXT NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                Transaction_id VARCHAR(50) PRIMARY KEY,
                acn VARCHAR(50),
                cid VARCHAR(50),
                aod DATE,
                dr_cr VARCHAR(10),
                txt_amount DECIMAL(15,2),
                closing_bal DECIMAL(15,2),
                channel VARCHAR(50),
                narration VARCHAR(255),
                occupation VARCHAR(100),
                turnovers DECIMAL(15,2),
                status VARCHAR(5) DEFAULT 'N'
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS Alert_details (
                alert_id INT AUTO_INCREMENT PRIMARY KEY,
                acn VARCHAR(50),
                cid_num VARCHAR(50),
                rule_name VARCHAR(150),
                rule_id INT,
                alert_timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Initialize default system rule engine toggle status
        cursor.execute("""
            INSERT INTO system_settings (setting_name, status) 
            VALUES ('rule_engine', 'OFF') 
            ON DUPLICATE KEY UPDATE setting_name = setting_name
        """)

        # Clean up old duplicate rule "New Account ATM Withdrawal" if present in DB
        cursor.execute("DELETE FROM rules WHERE rule_name = 'New Account ATM Withdrawal'")

        # Insert standard 3 default sample rules into DB if not present
        for path, rdata in sample_rules.items():
            r_name = rdata['rule_name']
            cursor.execute("SELECT rule_id FROM rules WHERE rule_name = %s", (r_name,))
            if not cursor.fetchone():
                cursor.execute(
                    "INSERT INTO rules (rule_id, rule_name, rule_data) VALUES (%s, %s, %s)",
                    (rdata['rule_id'], r_name, json.dumps(rdata))
                )

        conn.commit()
        cursor.close()
    except Exception as e:
        print("[Database Initialization Note]:", str(e))
    finally:
        if conn:
            conn.close()

# Execute automatic initialization
setup_default_pickles_and_settings()

# =========================================================================
# HELPER: LOAD ALL PICKLE RULES FROM DISK
# =========================================================================
def load_pickle_rules():
    """Dynamically loads all .pkl files from models/ directory."""
    rules = {}
    model_dir = 'models'
    if os.path.exists(model_dir):
        for fname in sorted(os.listdir(model_dir)):
            if fname.endswith('.pkl'):
                path = os.path.join(model_dir, fname)
                try:
                    with open(path, 'rb') as f:
                        data = pickle.load(f)
                        rules[data.get('rule_id', fname)] = data
                except Exception as e:
                    print(f"Error loading pickle {path}: {e}")
    return rules

# =========================================================================
# CHART GENERATION ENGINE USING MATPLOTLIB
# =========================================================================
def generate_1week_alert_charts():
    """Generates 7-Day Alert Trend Bar Chart and Rule Breakdown Pie Chart."""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT DATE(alert_timestamp) AS alert_date, rule_name, COUNT(*) AS total_alerts
            FROM Alert_details
            WHERE alert_timestamp >= NOW() - INTERVAL 7 DAY
            GROUP BY DATE(alert_timestamp), rule_name
            ORDER BY alert_date ASC
        """)
        date_rule_rows = cursor.fetchall()

        cursor.execute("""
            SELECT rule_name, COUNT(*) AS total_alerts
            FROM Alert_details
            WHERE alert_timestamp >= NOW() - INTERVAL 7 DAY
            GROUP BY rule_name
            ORDER BY total_alerts DESC
        """)
        rule_breakdown = cursor.fetchall()
        cursor.close()

        today = date.today()
        dates_list = [(today - timedelta(days=i)) for i in range(6, -1, -1)]
        x_labels = [d.strftime('%b %d') for d in dates_list]

        r1_counts = {d: 0 for d in dates_list}
        r2_counts = {d: 0 for d in dates_list}
        r3_counts = {d: 0 for d in dates_list}

        for row in date_rule_rows:
            ad = row['alert_date']
            if isinstance(ad, str):
                ad = datetime.strptime(ad, '%Y-%m-%d').date()
            elif isinstance(ad, datetime):
                ad = ad.date()
            
            rname = str(row['rule_name']).lower()
            cnt = row['total_alerts']

            if ad in dates_list:
                if 'gst' in rname:
                    r1_counts[ad] += cnt
                elif 'high value' in rname:
                    r2_counts[ad] += cnt
                elif 'atm' in rname:
                    r3_counts[ad] += cnt

        y1 = list(r1_counts.values())
        y2 = list(r2_counts.values())
        y3 = list(r3_counts.values())

        # --- BAR CHART ---
        fig_bar, ax_bar = plt.subplots(figsize=(6.5, 4))
        x = np.arange(len(x_labels))
        width = 0.25

        rects1 = ax_bar.bar(x - width, y1, width, label='GST Refund', color='#f59e0b')
        rects2 = ax_bar.bar(x, y2, width, label='High Value Credit', color='#ef4444')
        rects3 = ax_bar.bar(x + width, y3, width, label='New A/C + ATM', color='#10b981')

        ax_bar.set_title('Daily Alert Trend by Rule (Last 7 Days)', fontsize=11, fontweight='bold', pad=10, color='#0f172a')
        ax_bar.set_ylabel('Number of Alerts', fontsize=9, color='#475569')
        ax_bar.set_xticks(x)
        ax_bar.set_xticklabels(x_labels, rotation=15, ha='right', fontsize=8)
        ax_bar.legend(fontsize=7, loc='upper left')
        ax_bar.grid(axis='y', linestyle='--', alpha=0.4)

        all_vals = y1 + y2 + y3
        max_val = max(all_vals) if (all_vals and max(all_vals) > 0) else 10
        ax_bar.set_ylim(0, max_val * 1.25)

        for rects in [rects1, rects2, rects3]:
            for bar in rects:
                h = bar.get_height()
                if h > 0:
                    ax_bar.text(
                        bar.get_x() + bar.get_width()/2., h + (max_val * 0.02),
                        f'{int(h)}', ha='center', va='bottom', fontsize=7, fontweight='bold', color='#1e293b'
                    )

        plt.tight_layout()
        buf_bar = io.BytesIO()
        plt.savefig(buf_bar, format='png', dpi=100)
        buf_bar.seek(0)
        bar_b64 = base64.b64encode(buf_bar.getvalue()).decode('utf-8')
        plt.close(fig_bar)

        # --- PIE CHART ---
        fig_pie, ax_pie = plt.subplots(figsize=(6, 4))
        if rule_breakdown:
            palette = ['#f59e0b', '#ef4444', '#10b981', '#3b82f6', '#8b5cf6', '#ec4899']
            labels = [row['rule_name'] for row in rule_breakdown]
            sizes = [row['total_alerts'] for row in rule_breakdown]
            pie_colors = palette[:len(labels)] if len(labels) <= len(palette) else palette * 2
            
            ax_pie.pie(
                sizes, 
                labels=labels, 
                autopct='%1.1f%%', 
                startangle=140, 
                colors=pie_colors[:len(labels)],
                wedgeprops={'edgecolor': 'white', 'linewidth': 1.5}
            )
            ax_pie.set_title('Alert Occurrence Breakdown (Last 7 Days)', fontsize=11, fontweight='bold', pad=10, color='#0f172a')
        else:
            ax_pie.text(0.5, 0.5, 'No Alert Data Available\n(Last 7 Days)', ha='center', va='center', fontsize=11, color='gray')
            ax_pie.set_title('Alert Occurrence Breakdown (Last 7 Days)', fontsize=11, fontweight='bold', color='#0f172a')

        plt.tight_layout()
        buf_pie = io.BytesIO()
        plt.savefig(buf_pie, format='png', dpi=100)
        buf_pie.seek(0)
        pie_b64 = base64.b64encode(buf_pie.getvalue()).decode('utf-8')
        plt.close(fig_pie)

        return bar_b64, pie_b64

    except Exception as e:
        print("[Chart Generation Error]:", str(e))
        return None, None
    finally:
        if conn:
            conn.close()

# =========================================================================
# 1. USER AUTHENTICATION & DASHBOARD ROUTES
# =========================================================================

@app.route('/')
def home():
    return render_template('login.html')

@app.route('/login', methods=['POST'])
def login():
    user_name = request.form.get('username')
    password = request.form.get('password')

    if not password or len(password) < 4 or len(password) > 20:
        flash("Login Failure: Password must be 4-20 characters long!")
        return redirect(url_for('home'))

    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE user_name = %s", (user_name,))
        user_record = cursor.fetchone()

        if not user_record:
            hashed_password = generate_password_hash(password)
            cursor.execute(
                "INSERT INTO users (user_name, password) VALUES (%s, %s)",
                (user_name, hashed_password)
            )
            conn.commit()
            session['username'] = user_name
            return redirect(url_for('dashboard'))

        if user_record and check_password_hash(user_record['password'], password):
            session['username'] = user_name
            return redirect(url_for('dashboard'))
            
        flash("Login Failure: Invalid identification credentials!")
        return redirect(url_for('home'))

    except Exception as e:
        flash(f"Database Error: {str(e)}")
        return redirect(url_for('home'))
    finally:
        if conn:
            conn.close()

@app.route('/dashboard')
def dashboard():
    bar_chart, pie_chart = generate_1week_alert_charts()
    return render_template('dashboard.html', bar_chart=bar_chart, pie_chart=pie_chart)

@app.route('/api/get-charts', methods=['GET'])
def api_get_charts():
    bar_chart, pie_chart = generate_1week_alert_charts()
    return jsonify({
        "status": "success",
        "bar_chart": f"data:image/png;base64,{bar_chart}" if bar_chart else None,
        "pie_chart": f"data:image/png;base64,{pie_chart}" if pie_chart else None
    })

@app.route('/api/get-telemetry', methods=['GET'])
def api_get_telemetry():
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        cursor.execute("SELECT COUNT(*) AS total FROM transactions")
        total_txns = cursor.fetchone()['total']

        cursor.execute("SELECT COUNT(*) AS processed FROM transactions WHERE status = 'Y'")
        processed_txns = cursor.fetchone()['processed']

        cursor.execute("SELECT COUNT(*) AS alerts FROM Alert_details")
        total_alerts = cursor.fetchone()['alerts']

        cursor.execute("SELECT status FROM system_settings WHERE setting_name = 'rule_engine'")
        setting = cursor.fetchone()
        engine_status = setting['status'] if setting else 'OFF'

        return jsonify({
            "status": "success",
            "total_records": total_txns,
            "processed_records": processed_txns,
            "total_alerts": total_alerts,
            "engine_status": engine_status
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        if conn:
            conn.close()

@app.route('/api/get-alert-summary', methods=['GET'])
def api_get_alert_summary():
    conn = None
    try:
        from_date = request.args.get('from_date')
        to_date = request.args.get('to_date')

        conn = get_db_connection()
        cursor = conn.cursor()

        query = """
            SELECT rule_name, COUNT(*) AS total_triggered
            FROM Alert_details
            WHERE 1=1
        """
        params = []

        if from_date:
            query += " AND DATE(alert_timestamp) >= %s"
            params.append(from_date)
        if to_date:
            query += " AND DATE(alert_timestamp) <= %s"
            params.append(to_date)

        query += " GROUP BY rule_name ORDER BY total_triggered DESC"

        cursor.execute(query, params)
        summary = cursor.fetchall()

        return jsonify({"status": "success", "summary": summary})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        if conn:
            conn.close()

@app.route('/api/get-reports', methods=['GET'])
def api_get_reports():
    conn = None
    try:
        from_date = request.args.get('from_date')
        to_date = request.args.get('to_date')

        conn = get_db_connection()
        cursor = conn.cursor()

        query = """
            SELECT alert_id, acn, cid_num, rule_name, alert_timestamp
            FROM Alert_details
            WHERE 1=1
        """
        params = []

        if from_date:
            query += " AND DATE(alert_timestamp) >= %s"
            params.append(from_date)
        if to_date:
            query += " AND DATE(alert_timestamp) <= %s"
            params.append(to_date)

        query += " ORDER BY alert_timestamp DESC LIMIT 200"

        cursor.execute(query, params)
        alerts = cursor.fetchall()

        for alt in alerts:
            if alt.get('alert_timestamp'):
                alt['alert_timestamp'] = alt['alert_timestamp'].strftime('%Y-%m-%d %H:%M:%S')

        return jsonify({"status": "success", "reports": alerts})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        if conn:
            conn.close()

@app.route('/logout', methods=['GET'])
def logout():
    session.clear()
    return redirect(url_for('home'))

# =========================================================================
# 2. RULES MANAGEMENT (FETCH, UPDATE, DELETE, AND ADD NEW RULES)
# =========================================================================

@app.route('/api/get-rules', methods=['GET'])
def api_get_rules():
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT rule_id, rule_name, rule_data FROM rules ORDER BY rule_id ASC")
        rules_db = cursor.fetchall()
        
        for r in rules_db:
            if isinstance(r.get('rule_data'), str):
                try:
                    r['rule_data'] = json.loads(r['rule_data'])
                except Exception:
                    pass

        return jsonify({"status": "success", "rules": rules_db})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        if conn:
            conn.close()

@app.route('/add-rule', methods=['POST'])
def add_rule():
    conn = None
    try:
        rule_data = request.get_json()
        rule_name = rule_data.get('rule_name', 'New Custom Rule').strip()
        category = rule_data.get('category', 'Txn Monitoring')
        description = rule_data.get('description', 'User defined rule')
        risk_score = rule_data.get('risk_score', 'MEDIUM')
        custom_id = rule_data.get('custom_id', 'rule_custom_1')

        if not rule_name:
            return jsonify({"status": "error", "message": "Rule name cannot be empty!"}), 400

        conn = get_db_connection()
        cursor = conn.cursor()

        cursor.execute("SELECT rule_id FROM rules WHERE rule_name = %s", (rule_name,))
        if cursor.fetchone():
            return jsonify({"status": "error", "message": f"Rule '{rule_name}' already exists!"}), 400

        raw_json_string = json.dumps(rule_data)
        cursor.execute("INSERT INTO rules (rule_name, rule_data) VALUES (%s, %s)", (rule_name, raw_json_string))
        conn.commit()
        new_rule_id = cursor.lastrowid

        safe_fname = "".join(c for c in rule_name if c.isalnum() or c in (' ', '_')).rstrip().replace(' ', '_').lower()
        pkl_path = f'models/rule_{new_rule_id}_{safe_fname}.pkl'

        pdata = {
            'rule_id': new_rule_id,
            'rule_name': rule_name,
            'category': category,
            'description': description,
            'risk_score': risk_score,
            'custom_id': custom_id,
            'matrix_conditions': rule_data.get('conditions', [])
        }

        with open(pkl_path, 'wb') as f:
            pickle.dump(pdata, f)

        return jsonify({
            "status": "success",
            "message": f"New Rule '{rule_name}' created and saved successfully!",
            "rule_id": new_rule_id
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        if conn:
            conn.close()

@app.route('/save-rule', methods=['POST'])
def save_rule():
    conn = None
    try:
        rule_data = request.get_json()
        rule_name = rule_data.get('rule_name', 'Unnamed Rule')
        raw_json_string = json.dumps(rule_data)

        conn = get_db_connection()
        cursor = conn.cursor()
        
        cursor.execute("SELECT rule_id FROM rules WHERE rule_name = %s", (rule_name,))
        existing = cursor.fetchone()

        if existing:
            rule_id = existing['rule_id']
            cursor.execute("UPDATE rules SET rule_data = %s WHERE rule_id = %s", (raw_json_string, rule_id))
        else:
            cursor.execute("INSERT INTO rules (rule_name, rule_data) VALUES (%s, %s)", (rule_name, raw_json_string))
            rule_id = cursor.lastrowid

        conn.commit()

        r_name_lower = rule_name.lower()
        if 'gst' in r_name_lower:
            pkl_path = 'models/rule_1_gst_refund.pkl'
        elif 'high value' in r_name_lower:
            pkl_path = 'models/rule_2_high_value.pkl'
        elif 'atm' in r_name_lower:
            pkl_path = 'models/rule_3_new_atm.pkl'
        else:
            safe_fname = "".join(c for c in rule_name if c.isalnum() or c in (' ', '_')).rstrip().replace(' ', '_').lower()
            pkl_path = f'models/rule_{rule_id}_{safe_fname}.pkl'

        pdata = {
            'rule_id': rule_id,
            'rule_name': rule_name,
            'category': rule_data.get('category', 'Txn Monitoring'),
            'description': rule_data.get('description', ''),
            'risk_score': rule_data.get('risk_score', 'MEDIUM'),
            'custom_id': rule_data.get('custom_id', f'rule_custom_{rule_id}'),
            'matrix_conditions': rule_data.get('conditions', [])
        }

        with open(pkl_path, 'wb') as f:
            pickle.dump(pdata, f)

        return jsonify({
            "status": "success", 
            "message": f"Rule '{rule_name}' matrix saved and exported successfully!",
            "rule_id": rule_id
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        if conn:
            conn.close()

@app.route('/api/delete-rule', methods=['POST'])
def delete_rule():
    conn = None
    try:
        data = request.get_json()
        rule_name = data.get('rule_name')

        if not rule_name:
            return jsonify({"status": "error", "message": "Rule name is required!"}), 400

        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM rules WHERE rule_name = %s", (rule_name,))
        conn.commit()

        model_dir = 'models'
        if os.path.exists(model_dir):
            for fname in os.listdir(model_dir):
                if fname.endswith('.pkl'):
                    path = os.path.join(model_dir, fname)
                    try:
                        with open(path, 'rb') as f:
                            rdata = pickle.load(f)
                            if rdata.get('rule_name') == rule_name:
                                os.remove(path)
                    except Exception:
                        pass

        return jsonify({"status": "success", "message": f"Rule '{rule_name}' deleted successfully!"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        if conn:
            conn.close()

# =========================================================================
# 3. SOURCE DATA PULLING ROUTE (1,000 TRANSACTIONS GENERATOR)
# =========================================================================

@app.route('/api/pull-data', methods=['POST'])
def api_pull_data():
    """Source pulling: Fetches/generates 1000 txns into database with status = 'N'."""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        cursor.execute("TRUNCATE TABLE transactions;")

        channels = ['upi', 'netbanking', 'atm', 'cash', 'cheque']
        occupations = ['Business', 'Retired', 'Farmer', 'Teacher', 'Lawyer', 'Engineer', 'Student']
        narrations = [
            'GST Refund Deposit',
            'Premature Deposit Withdrawal',
            'ATM Cash Withdrawal',
            'Salary Credit',
            'Vendor Transfer',
            'UPI Payment'
        ]
        dr_cr_options = ['DR', 'CR']

        account_pool = []
        for i in range(1, 351):
            acn = f"ACC{100000 + i}"
            cid = f"CID{8000 + i}"
            repeats = random.randint(2, 4)
            account_pool.extend([(acn, cid)] * repeats)

        random.shuffle(account_pool)

        while len(account_pool) < 1000:
            account_pool.append((f"ACC{random.randint(100351, 100500)}", f"CID{random.randint(8351, 8500)}"))
        account_pool = account_pool[:1000]

        insert_query = """
            INSERT INTO transactions 
            (Transaction_id, acn, cid, aod, dr_cr, txt_amount, closing_bal, channel, narration, occupation, turnovers, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """

        records = []
        start_date = date.today() - timedelta(days=120)

        for idx in range(1, 1001):
            txn_id = f"TXN_{idx}"
            acn, cid = account_pool[idx - 1]
            narration = random.choice(narrations)

            if 'gst' in narration.lower():
                dr_cr = 'CR'
                aod = (date.today() - timedelta(days=random.randint(5, 80))).strftime('%Y-%m-%d')
            else:
                dr_cr = random.choice(dr_cr_options)
                aod = (start_date + timedelta(days=random.randint(0, 120))).strftime('%Y-%m-%d')

            txt_amount = round(random.uniform(500.0, 650000.0), 2)
            closing_bal = round(random.uniform(50000.0, 1500000.0), 2)
            channel = random.choice(channels)
            occupation = random.choice(occupations)
            turnovers = random.randint(30000, 1000000)
            status = "N"

            records.append((
                txn_id, acn, cid, aod, dr_cr, txt_amount, 
                closing_bal, channel, narration, occupation, turnovers, status,
            ))

        cursor.executemany(insert_query, records)
        conn.commit()

        return jsonify({
            "status": "success", 
            "message": "Successfully pulled 1,000 transactions into database!"
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        if conn:
            conn.close()

# =========================================================================
# 4. SYSTEM SETTINGS & TABLE VERIFICATION ROUTES
# =========================================================================

@app.route('/api/toggle-engine', methods=['POST'])
def toggle_engine():
    conn = None
    try:
        data = request.get_json()
        new_status = data.get('status', 'OFF')

        conn = get_db_connection()
        cursor = conn.cursor()
        
        cursor.execute(
            """
            INSERT INTO system_settings (setting_name, status) 
            VALUES ('rule_engine', %s) 
            ON DUPLICATE KEY UPDATE status = %s
            """, 
            (new_status, new_status)
        )
        conn.commit()

        return jsonify({
            "status": "success", 
            "message": f"Rule Engine status set to '{new_status}' in system_settings!"
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        if conn:
            conn.close()

@app.route('/api/verify-all-tables', methods=['GET'])
def verify_all_tables():
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        cursor.execute("SELECT COUNT(*) AS count FROM users")
        users_cnt = cursor.fetchone()['count']

        cursor.execute("SELECT COUNT(*) AS count FROM transactions")
        txns_cnt = cursor.fetchone()['count']

        cursor.execute("SELECT COUNT(*) AS count FROM rules")
        rules_cnt = cursor.fetchone()['count']

        cursor.execute("SELECT * FROM system_settings WHERE setting_name = 'rule_engine'")
        setting_res = cursor.fetchone()

        cursor.execute("SELECT COUNT(*) AS count FROM Alert_details")
        alerts_cnt = cursor.fetchone()['count']

        return jsonify({
            "status": "success",
            "data_counts": {
                "users_table": users_cnt,
                "transactions_table": txns_cnt,
                "rules_table": rules_cnt,
                "system_settings_engine_status": setting_res['status'] if setting_res else 'N/A',
                "alert_details_table": alerts_cnt
            }
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        if conn:
            conn.close()

# =========================================================================
# 5. RULE ENGINE SCHEDULER (20 RECORDS / 10 SECONDS MODERATION)
# =========================================================================

def background_rule_scheduler():
    """
    SCHEDULER ENGINE:
    - Runs in background every 10 seconds.
    - Pulls 20 records at a time WHERE status = 'N'.
    - Checks records against active rules.
    - Inserts alerts into Alert_details (acn, cid_num, rule_name, rule_id) if triggered.
    - Updates status = 'Y' at the end of evaluation.
    """
    while True:
        conn = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()

            cursor.execute("SELECT status FROM system_settings WHERE setting_name = 'rule_engine'")
            setting = cursor.fetchone()
            engine_status = setting['status'] if setting else 'OFF'

            if engine_status == 'ON':
                cursor.execute("SELECT rule_id, rule_name FROM rules")
                active_rules_from_db = cursor.fetchall()

                db_rule_lookup = {}
                for r in active_rules_from_db:
                    clean_name = r['rule_name'].strip().lower()
                    db_rule_lookup[clean_name] = (r['rule_id'], r['rule_name'])

                def resolve_db_rule(search_str):
                    s_clean = search_str.strip().lower()
                    if s_clean in db_rule_lookup:
                        return db_rule_lookup[s_clean]
                    for k, v in db_rule_lookup.items():
                        if s_clean in k or k in s_clean:
                            return v
                    return None, search_str

                cursor.execute("SELECT * FROM transactions WHERE status = 'N' LIMIT 20")
                transactionList = cursor.fetchall()

                pickle_rules = load_pickle_rules()

                for txn in transactionList:
                    acn = txn['acn']
                    cid = txn['cid']
                    amount = float(txn.get('txt_amount', 0))
                    channel = str(txn.get('channel', '')).lower().strip()
                    narration = str(txn.get('narration', '')).lower().strip()
                    dr_cr = str(txn.get('dr_cr', '')).upper().strip()
                    
                    aod_val = txn.get('aod')
                    if isinstance(aod_val, str):
                        aod_date = datetime.strptime(aod_val, "%Y-%m-%d").date()
                    elif isinstance(aod_val, datetime):
                        aod_date = aod_val.date()
                    elif isinstance(aod_val, date):
                        aod_date = aod_val
                    else:
                        aod_date = date.today()
                    
                    aod_days = (date.today() - aod_date).days

                    cursor.execute("""
                        SELECT 
                            COALESCE(SUM(CASE WHEN UPPER(dr_cr) = 'CR' THEN txt_amount ELSE 0 END), 0) AS cum_credit,
                            COALESCE(SUM(CASE WHEN UPPER(dr_cr) = 'DR' THEN txt_amount ELSE 0 END), 0) AS cum_debit
                        FROM transactions 
                        WHERE acn = %s
                    """, (acn,))
                    sums = cursor.fetchone()
                    cum_credit = float(sums['cum_credit']) if sums else 0.0
                    cum_debit = float(sums['cum_debit']) if sums else 0.0

                    # ---------------- RULE 1: GST Refund ----------------
                    rule1_meta = pickle_rules.get(1, {})
                    r1_aod = rule1_meta.get('aod_max', 90)
                    r1_kw = str(rule1_meta.get('keyword', 'gst')).lower()
                    r1_drcr = str(rule1_meta.get('drcr', 'CR')).upper()

                    if (aod_days <= r1_aod) and (r1_kw in narration) and (dr_cr == r1_drcr):
                        real_id, real_name = resolve_db_rule("GST Refund")
                        if real_id:
                            cursor.execute("""
                                INSERT INTO Alert_details (acn, cid_num, rule_name, rule_id, alert_timestamp) 
                                VALUES (%s, %s, %s, %s, NOW())
                            """, (acn, cid, real_name, real_id))

                    # ---------------- RULE 2: High Value Credit ----------------
                    rule2_meta = pickle_rules.get(2, {})
                    r2_aod = rule2_meta.get('aod_max', 90)
                    r2_ex_kw = str(rule2_meta.get('exclude_keyword', 'premature')).lower()
                    r2_min_cred = rule2_meta.get('min_cum_credit', 500000.00)

                    if (aod_days <= r2_aod) and (r2_ex_kw not in narration) and (cum_credit >= r2_min_cred):
                        real_id, real_name = resolve_db_rule("High value credit in new account")
                        if real_id:
                            cursor.execute("""
                                INSERT INTO Alert_details (acn, cid_num, rule_name, rule_id, alert_timestamp) 
                                VALUES (%s, %s, %s, %s, NOW())
                            """, (acn, cid, real_name, real_id))

                    # ---------------- RULE 3: New account followed by ATM withdrawal ----------------
                    rule3_meta = pickle_rules.get(3, {})
                    r3_aod = rule3_meta.get('aod_max', 30)
                    r3_min_cred = rule3_meta.get('min_cum_credit', 500000.00)
                    r3_min_deb = rule3_meta.get('min_cum_debit', 400000.00)
                    r3_channel = str(rule3_meta.get('channel', 'atm')).lower()

                    if (aod_days <= r3_aod) and (cum_credit >= r3_min_cred) and (cum_debit >= r3_min_deb) and (channel == r3_channel):
                        real_id, real_name = resolve_db_rule("New account followed by ATM withdrawal")
                        if real_id:
                            cursor.execute("""
                                INSERT INTO Alert_details (acn, cid_num, rule_name, rule_id, alert_timestamp) 
                                VALUES (%s, %s, %s, %s, NOW())
                            """, (acn, cid, real_name, real_id))

                    # ---------------- DYNAMIC / USER-ADDED RULES ----------------
                    for rid, rmeta in pickle_rules.items():
                        if rid not in [1, 2, 3]:
                            c_aod = rmeta.get('aod_max', 365)
                            c_kw = str(rmeta.get('keyword', '')).lower()
                            c_min_cred = rmeta.get('min_cum_credit', 0)
                            c_channel = str(rmeta.get('channel', '')).lower()
                            c_name = rmeta.get('rule_name', f'Custom Rule {rid}')

                            cond_aod = aod_days <= c_aod if c_aod else True
                            cond_kw = (c_kw in narration) if c_kw else True
                            cond_cred = (cum_credit >= c_min_cred) if c_min_cred > 0 else True
                            cond_chan = (channel == c_channel) if c_channel else True

                            if cond_aod and cond_kw and cond_cred and cond_chan:
                                real_id, real_name = resolve_db_rule(c_name)
                                cursor.execute("""
                                    INSERT INTO Alert_details (acn, cid_num, rule_name, rule_id, alert_timestamp) 
                                    VALUES (%s, %s, %s, %s, NOW())
                                """, (acn, cid, real_name, real_id or rid))

                    cursor.execute("UPDATE transactions SET status = 'Y' WHERE Transaction_id = %s", (txn['Transaction_id'],))
                
                conn.commit()

            cursor.close()
        except Exception as e:
            print("[Scheduler Execution Error]:", str(e))
        finally:
            if conn:
                conn.close()

        time.sleep(10)

# Run background scheduler thread
scheduler_worker = threading.Thread(target=background_rule_scheduler, daemon=True)
scheduler_worker.start()

if __name__ == '__main__':
    app.run(debug=True)