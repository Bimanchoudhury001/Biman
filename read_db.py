import sqlite3

conn = sqlite3.connect('users.db')
cursor = conn.cursor()

# Query your brand new exact fields
cursor.execute("SELECT user_id, user_name, password, created_dt FROM users")
rows = cursor.fetchall()

print("\n--- LIVE SQLITE DATABASE: 'users' TABLE ---")
print(f"{'user_id':<8} | {'user_name':<10} | {'created_dt':<20} | {'password (Encrypted Hash)'}")
print("-" * 90)
for row in rows:
    print(f"{row[0]:<8} | {row[1]:<10} | {row[2]:<20} | {row[3]}")
print("----------------------------------------------------------------------------------------\n")

conn.close()