import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
import pickle

# Helper configuration tool to generate distinct mock datasets for our rules
def create_model_and_pickle(model_name, features, X_train, y_train, dummy_test_cases):
    print(f"\n--- Training Engine Initialization: {model_name} ---")
    
    # Initialize and fit the ensemble classifier structure
    clf = RandomForestClassifier(n_estimators=10, random_state=42)
    clf.fit(X_train, y_train)
    
    # Save the serialized structure model out to environment disk node
    filename = f"{model_name.lower().replace(' ', '_')}_model.pkl"
    with open(filename, 'wb') as file:
        pickle.load = pickle.dump(clf, file)
    print(f"✓ Binary serialization successful! Saved as: {filename}")
    
    # TEST SECTION: Instantly load the pickle back to verify standalone operations
    with open(filename, 'rb') as file:
        loaded_model = pickle.load(file)
        
    print(f"-> Validating operational integrity with live dummy profiles:")
    for idx, test_profile in enumerate(dummy_test_cases):
        df_test = pd.DataFrame([test_profile], columns=features)
        prediction = loaded_model.predict(df_test)[0]
        status_flag = "⚠️ FRAUD/ALERT TRIGGERED" if prediction == 1 else "✅ PASS COMPLIANCE"
        print(f"   Test Profile {idx + 1} Input: {test_profile} -> Evaluation: {status_flag}")

# ==========================================
# RULE 1 DATA GENERATION: GST Refund Matrix
# Features: [account_opening_days, is_gst_keyword, is_credit_type]
# ==========================================
X1 = np.array([
    [45, 1, 1],   # Match: New account, GST, Credit -> Alert (1)
    [120, 1, 1],  # Fail: Old account (>90 days)    -> Pass (0)
    [30, 0, 1],   # Fail: Not GST narration         -> Pass (0)
    [15, 1, 0],   # Fail: Debit transaction type    -> Pass (0)
    [80, 1, 1]    # Match: New account, GST, Credit -> Alert (1)
])
y1 = np.array([1, 0, 0, 0, 1])

r1_test = [
    [20, 1, 1],  # Should Alert (20 days old, GST keyword, Credit transaction)
    [150, 1, 1]  # Should Pass (Account too old to evaluate)
]
create_model_and_pickle("GST Refund", ["acct_days", "is_gst", "is_cr"], X1, y1, r1_test)

# ==========================================
# RULE 2 DATA GENERATION: High Value Credit
# Features: [account_opening_days, is_premature_keyword, cumulative_credit]
# ==========================================
X2 = np.array([
    [50, 0, 600000],  # Match: New acct, not premature, >500k -> Alert (1)
    [20, 1, 700000],  # Fail: Narration is premature           -> Pass (0)
    [110, 0, 900000], # Fail: Old account (>90 days)           -> Pass (0)
    [40, 0, 100000],  # Fail: Value under 500k                 -> Pass (0)
    [65, 0, 550000]   # Match: New acct, not premature, >500k -> Alert (1)
])
y2 = np.array([1, 0, 0, 0, 1])

r2_test = [
    [10, 0, 850000], # Should Alert (New account, massive credit volume)
    [45, 0, 200000]  # Should Pass (Value is safe)
]
create_model_and_pickle("High Value Credit", ["acct_days", "is_premature", "cum_credit"], X2, y2, r2_test)

# ==========================================
# RULE 3 DATA GENERATION: New Account followed by ATM Withdrawal
# Features: [account_opening_days, cum_credit, cum_debit, is_atm_channel]
# ==========================================
X3 = np.array([
    [15, 60000, 45000, 1],  # Match: <30 days, credit>50k, debit>40k, ATM -> Alert (1)
    [45, 70000, 50000, 1],  # Fail: Account too old (>30 days)            -> Pass (0)
    [10, 20000, 45000, 1],  # Fail: Credit volume too low                 -> Pass (0)
    [20, 90000, 10000, 1],  # Fail: Debit volume too low                  -> Pass (0)
    [12, 65000, 42000, 0],  # Fail: Done via Web, not ATM channel         -> Pass (0)
    [5, 55000, 41000, 1]    # Match: <30 days, credit>50k, debit>40k, ATM -> Alert (1)
])
y3 = np.array([1, 0, 0, 0, 0, 1])

r3_test = [
    [8, 75000, 48000, 1], # Should Alert (Meets all parameters)
    [12, 75000, 5000, 1]  # Should Pass (Debit volume hasn't passed risk tier)
]
create_model_and_pickle("ATM Withdrawal", ["acct_days", "cum_credit", "cum_debit", "is_atm"], X3, y3, r3_test)