import sqlite3
import os

# Delete the old database so we start 100% fresh for the demo
if os.path.exists('database.db'):
    os.remove('database.db')

conn = sqlite3.connect('database.db')
cursor = conn.cursor()

# 1. Users Table
cursor.execute('''
CREATE TABLE Users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT,
    phone TEXT NOT NULL,
    password TEXT NOT NULL,
    role TEXT NOT NULL, 
    district TEXT,
    upi_id TEXT,
    pan_card TEXT,
    kyc_file TEXT,
    is_verified INTEGER DEFAULT 0
)
''')

# 2. Products Table (Added 'district' column here to be perfectly safe)
cursor.execute('''
CREATE TABLE Products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    seller_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    craft_type TEXT NOT NULL,
    unit TEXT DEFAULT 'Per Piece',
    stock INTEGER DEFAULT 10,
    description TEXT NOT NULL,
    price REAL NOT NULL,
    category TEXT NOT NULL,
    image_file TEXT NOT NULL,
    district TEXT,
    FOREIGN KEY(seller_id) REFERENCES Users(id)
)
''')

# 3. Orders Table
cursor.execute('''
CREATE TABLE Orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    buyer_id INTEGER NOT NULL,
    seller_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    quantity INTEGER DEFAULT 1,
    total_price REAL NOT NULL,
    custom_request TEXT,
    delivery_deadline TEXT,
    payment_method TEXT DEFAULT 'Pending',
    payment_status TEXT DEFAULT 'Unpaid',
    order_status TEXT DEFAULT 'New Order Received',
    tracking_number TEXT DEFAULT 'Not Dispatched',
    is_notified INTEGER DEFAULT 1,
    FOREIGN KEY(buyer_id) REFERENCES Users(id),
    FOREIGN KEY(seller_id) REFERENCES Users(id),
    FOREIGN KEY(product_id) REFERENCES Products(id)
)
''')

# 4. Gallery Table (FIXED: changed 'description' to 'caption' to perfectly match app.py)
cursor.execute('''
CREATE TABLE Gallery (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    image_file TEXT NOT NULL,
    caption TEXT NOT NULL
)
''')

conn.commit()
conn.close()
print("✅ Clean Database Created! Kalakuteera is ready for the Demo!")