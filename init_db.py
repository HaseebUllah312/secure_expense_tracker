import sqlite3
import os
from werkzeug.security import generate_password_hash

DATABASE = 'database.db'

conn = sqlite3.connect(DATABASE)
c = conn.cursor()

c.execute('''CREATE TABLE IF NOT EXISTS users
             (id INTEGER PRIMARY KEY AUTOINCREMENT,
              username TEXT UNIQUE NOT NULL,
              email TEXT UNIQUE NOT NULL,
              full_name TEXT NOT NULL,
              password TEXT NOT NULL,
              created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')

c.execute('''CREATE TABLE IF NOT EXISTS expenses
             (id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id INTEGER NOT NULL,
              amount REAL NOT NULL,
              currency TEXT NOT NULL,
              category TEXT NOT NULL,
              description TEXT,
              date DATE NOT NULL,
              created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
              FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE)''')

try:
    c.execute(
        'INSERT INTO users (username, email, full_name, password) VALUES (?, ?, ?, ?)',
        ('demo', 'demo@example.com', 'Demo User', generate_password_hash('demo123'))
    )
    conn.commit()
    print('Demo user created successfully!')
except sqlite3.IntegrityError:
    print('Demo user already exists.')

conn.close()
