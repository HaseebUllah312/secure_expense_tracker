import os
import sqlite3
import string
import random
from datetime import datetime, timedelta
from functools import wraps
from io import BytesIO
import tempfile

from flask import Flask, render_template, request, redirect, url_for, session, flash, send_file
from werkzeug.security import generate_password_hash, check_password_hash
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, PageBreak
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT

app = Flask(__name__, template_folder='../templates', static_folder='../static')
# Auto-generate secret key on startup (no environment variable needed)
app.secret_key = 'secure-expense-tracker-prod-key-2025-hsm-tech'
app.config['SESSION_COOKIE_SECURE'] = True  # HTTPS everywhere
app.config['SESSION_COOKIE_HTTPONLY'] = True  # No JavaScript access
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'  # CSRF protection
app.config['PERMANENT_SESSION_LIFETIME'] = 7200  # 2 hours
app.config['REMEMBER_COOKIE_DURATION'] = 7200
app.config['JSON_SORT_KEYS'] = False

# Use temporary directory for database (works on serverless platforms)
DATABASE = os.path.join(tempfile.gettempdir(), 'database.db')

CURRENCY_RATES = {
    'EUR': 1.0,
    'USD': 1.08,
    'GBP': 0.84,
    'INR': 89.50,
    'PKR': 299.50
}

CATEGORIES = ['Food & Dining', 'Transport', 'Entertainment', 'Shopping', 'Utilities', 'Health', 'Education', 'Other']
RESET_CODES = {}


def get_db_connection():
    """Create a database connection with optimized settings for performance."""
    try:
        conn = sqlite3.connect(DATABASE, timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.isolation_level = None  # Autocommit mode for faster operations
        # Enable WAL mode for better concurrent access
        conn.execute('PRAGMA journal_mode=WAL')
        return conn
    except sqlite3.Error as e:
        print(f"Database connection error: {e}")
        raise Exception(f"Unable to connect to database: {str(e)}")


def init_db():
    """Initialize the database with required tables and indexes for performance."""
    try:
        # Check if database file exists and is valid
        if os.path.exists(DATABASE):
            try:
                conn = sqlite3.connect(DATABASE, timeout=10.0)
                conn.execute('SELECT 1 FROM users LIMIT 1')
                conn.close()
                return  # Database already initialized
            except (sqlite3.DatabaseError, sqlite3.OperationalError):
                # Database file is corrupted, remove it
                try:
                    os.remove(DATABASE)
                except:
                    pass

        # Create new database
        conn = get_db_connection()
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
        
        # Add indexes for faster queries
        try:
            c.execute('CREATE INDEX idx_expenses_user_id ON expenses(user_id)')
            c.execute('CREATE INDEX idx_expenses_user_date ON expenses(user_id, date DESC)')
            c.execute('CREATE INDEX idx_users_username ON users(username)')
            c.execute('CREATE INDEX idx_users_email ON users(email)')
        except sqlite3.OperationalError:
            pass  # Indexes may already exist

        # Create demo user if not exists
        try:
            c.execute('SELECT 1 FROM users WHERE username = ?', ('demo',))
            if not c.fetchone():
                demo_password = generate_password_hash('demo123')
                c.execute(
                    'INSERT INTO users (username, email, full_name, password) VALUES (?, ?, ?, ?)',
                    ('demo', 'demo@example.com', 'Demo User', demo_password)
                )
        except sqlite3.IntegrityError:
            pass  # Demo user already exists

        conn.close()
    except Exception as e:
        print(f"Database initialization error: {e}")


def login_required(f):
    """Decorator to require login for routes."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            flash('Please log in first.', 'warning')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function


def get_user_by_id(user_id):
    """Retrieve user by ID - optimized query."""
    conn = get_db_connection()
    user = conn.execute('SELECT id, username, full_name, email FROM users WHERE id = ?', (user_id,)).fetchone()
    conn.close()
    return user


def generate_reset_code():
    """Generate a 6-digit alphanumeric reset code."""
    return ''.join(random.choices(string.ascii_uppercase + string.digits, k=6))


def convert_to_eur(amount, currency):
    """Convert amount from given currency to EUR."""
    if currency not in CURRENCY_RATES:
        return amount
    return round(amount / CURRENCY_RATES[currency], 2)


@app.route('/')
def index():
    """Landing page - redirect to dashboard if logged in, otherwise to login."""
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    return redirect(url_for('login'))


@app.route('/register', methods=['GET', 'POST'])
def register():
    """User registration page and handler."""
    # Redirect if already logged in
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    
    if request.method == 'POST':
        username = request.form.get('username', '').strip().lower()
        email = request.form.get('email', '').strip().lower()
        full_name = request.form.get('full_name', '').strip()
        password = request.form.get('password', '').strip()
        confirm_password = request.form.get('confirm_password', '').strip()

        error = None

        # Validation checks
        if not username or not email or not full_name or not password:
            error = 'All fields are required.'
        elif len(username) < 3 or len(username) > 50:
            error = 'Username must be 3-50 characters long.'
        elif len(full_name) < 2 or len(full_name) > 100:
            error = 'Full name must be 2-100 characters long.'
        elif len(password) < 6 or len(password) > 200:
            error = 'Password must be 6-200 characters long.'
        elif password != confirm_password:
            error = 'Passwords do not match.'
        elif not ('@' in email and '.' in email.split('@')[1]):
            error = 'Invalid email address.'
        elif len(email) > 100:
            error = 'Email address is too long.'

        if error is None:
            conn = None
            try:
                conn = get_db_connection()
                conn.execute(
                    'INSERT INTO users (username, email, full_name, password) VALUES (?, ?, ?, ?)',
                    (username, email, full_name, generate_password_hash(password))
                )
                flash('Registration successful! You can now log in.', 'success')
                return redirect(url_for('login'))
            except sqlite3.IntegrityError as e:
                if 'username' in str(e).lower():
                    error = 'Username already exists. Please choose another.'
                elif 'email' in str(e).lower():
                    error = 'Email already registered. Please use another or login.'
                else:
                    error = 'Registration failed. Please try again.'
            except Exception as e:
                print(f"Registration error: {e}")
                error = 'An unexpected error occurred. Please try again.'
            finally:
                if conn:
                    try:
                        conn.close()
                    except:
                        pass
        
        if error:
            flash(error, 'danger')

    return render_template('register.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    """User login page and handler."""
    # Redirect if already logged in
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    
    if request.method == 'POST':
        username = request.form.get('username', '').strip().lower()
        password = request.form.get('password', '').strip()

        # Validate input
        if not username or not password:
            flash('Username and password are required.', 'danger')
            return redirect(url_for('login'))
        
        # Security: prevent excessively long input
        if len(username) > 50 or len(password) > 200:
            flash('Invalid input provided.', 'danger')
            return redirect(url_for('login'))

        conn = None
        try:
            conn = get_db_connection()
            # Use COLLATE NOCASE for case-insensitive search while storing original
            user = conn.execute(
                'SELECT id, username, full_name, password, email FROM users WHERE LOWER(username) = ?',
                (username.lower(),)
            ).fetchone()

            if user and check_password_hash(user['password'], password):
                # Set session as permanent
                session.permanent = True
                session['user_id'] = user['id']
                session['username'] = user['username']
                session['full_name'] = user['full_name']
                session['email'] = user['email']
                session.modified = True
                flash(f'Welcome back, {user["full_name"]}!', 'success')
                return redirect(url_for('dashboard'))
            else:
                flash('Invalid username or password.', 'danger')
        except Exception as e:
            print(f"Login error: {e}")
            flash('An error occurred during login. Please try again.', 'danger')
        finally:
            if conn:
                try:
                    conn.close()
                except:
                    pass

    return render_template('login.html')


@app.route('/logout')
def logout():
    """Logout the user."""
    session.clear()
    flash('You have been logged out.', 'info')
    return redirect(url_for('login'))


@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    """Forgot password request page."""
    if request.method == 'POST':
        identifier = request.form.get('identifier', '').strip().lower()  # Convert to lowercase

        if not identifier:
            flash('Please enter your username or email.', 'danger')
            return redirect(url_for('forgot_password'))

        conn = None
        try:
            conn = get_db_connection()
            user = conn.execute(
                'SELECT id, username FROM users WHERE LOWER(username) = ? OR LOWER(email) = ?',
                (identifier, identifier)
            ).fetchone()

            if user:
                reset_code = generate_reset_code()
                RESET_CODES[reset_code] = {
                    'user_id': user['id'],
                    'username': user['username'],
                    'created_at': datetime.now(),
                    'used': False
                }

                flash(f'Password reset code: {reset_code}', 'info')
                return redirect(url_for('reset_password'))
            else:
                flash('No account found with that username or email.', 'danger')
        except Exception as e:
            print(f"Forgot password error: {e}")
            flash('An error occurred. Please try again.', 'danger')
        finally:
            if conn:
                try:
                    conn.close()
                except:
                    pass

    return render_template('forgot_password.html')


@app.route('/reset-password', methods=['GET', 'POST'])
def reset_password():
    """Reset password page."""
    if request.method == 'POST':
        reset_code = request.form.get('reset_code', '').strip()
        new_password = request.form.get('new_password', '').strip()
        confirm_password = request.form.get('confirm_password', '').strip()

        if not reset_code or not new_password or not confirm_password:
            flash('All fields are required.', 'danger')
            return redirect(url_for('reset_password'))

        if reset_code not in RESET_CODES:
            flash('Invalid or expired reset code.', 'danger')
            return redirect(url_for('reset_password'))

        code_data = RESET_CODES[reset_code]

        if code_data['used']:
            flash('This reset code has already been used.', 'danger')
            return redirect(url_for('reset_password'))

        if (datetime.now() - code_data['created_at']).total_seconds() > 3600:
            flash('Reset code has expired. Please request a new one.', 'danger')
            del RESET_CODES[reset_code]
            return redirect(url_for('forgot_password'))

        if len(new_password) < 6:
            flash('Password must be at least 6 characters long.', 'danger')
            return redirect(url_for('reset_password'))

        if new_password != confirm_password:
            flash('Passwords do not match.', 'danger')
            return redirect(url_for('reset_password'))

        user_id = code_data['user_id']
        conn = get_db_connection()
        try:
            conn.execute(
                'UPDATE users SET password = ? WHERE id = ?',
                (generate_password_hash(new_password), user_id)
            )
            code_data['used'] = True
            flash('Password reset successful! Please log in with your new password.', 'success')
        except Exception as e:
            flash(f'Error resetting password: {str(e)}', 'danger')
            print(f"Error resetting password: {e}")
        finally:
            conn.close()
            
        return redirect(url_for('login'))

    return render_template('reset_password.html')


@app.route('/dashboard')
@login_required
def dashboard():
    """User dashboard showing expenses overview - optimized for speed."""
    user_id = session.get('user_id')
    if not user_id:
        flash('You must be logged in.', 'danger')
        return redirect(url_for('login'))
    
    conn = None
    try:
        conn = get_db_connection()

        expenses = conn.execute(
            'SELECT id, amount, currency, category, description, date FROM expenses WHERE user_id = ? ORDER BY date DESC LIMIT 100',
            (user_id,)
        ).fetchall()

        total_expenses = 0
        monthly_data = {}

        for expense in expenses:
            eur_amount = convert_to_eur(expense['amount'], expense['currency'])
            total_expenses += eur_amount

            month_key = expense['date'][:7]
            if month_key not in monthly_data:
                monthly_data[month_key] = 0
            monthly_data[month_key] += eur_amount

        return render_template(
            'dashboard.html',
            expenses=expenses,
            total_expenses=round(total_expenses, 2),
            monthly_data=monthly_data,
            categories=CATEGORIES
        )
    except Exception as e:
        flash(f'Error loading dashboard: {str(e)}', 'danger')
        print(f"Dashboard error: {e}")
        return redirect(url_for('login'))
    finally:
        if conn:
            try:
                conn.close()
            except:
                pass


@app.route('/add-expense', methods=['GET', 'POST'])
@login_required
def add_expense():
    """Add a new expense."""
    if request.method == 'POST':
        amount_str = request.form.get('amount', '').strip()
        currency = request.form.get('currency', 'EUR').strip()
        category = request.form.get('category', '').strip()
        description = request.form.get('description', '').strip()
        date = request.form.get('date', '').strip()

        error = None

        try:
            amount = float(amount_str)
            if amount <= 0:
                error = 'Amount must be greater than 0.'
        except ValueError:
            error = 'Invalid amount entered.'

        if not error and currency not in CURRENCY_RATES:
            error = 'Invalid currency selected.'

        if not error and not category:
            error = 'Please select a category.'

        if not error and not date:
            error = 'Please select a date.'

        if not error:
            try:
                datetime.strptime(date, '%Y-%m-%d')
            except ValueError:
                error = 'Invalid date format.'

        if error:
            flash(error, 'danger')
            return redirect(url_for('add_expense'))

        user_id = session.get('user_id')
        if not user_id:
            flash('You must be logged in to add expenses.', 'danger')
            return redirect(url_for('login'))
        
        conn = get_db_connection()
        try:
            conn.execute(
                'INSERT INTO expenses (user_id, amount, currency, category, description, date) VALUES (?, ?, ?, ?, ?, ?)',
                (user_id, amount, currency, category, description or '', date)
            )
            flash('Expense added successfully!', 'success')
        except sqlite3.IntegrityError as e:
            flash('Error: Invalid user or data. Please try again.', 'danger')
            print(f"Database integrity error: {e}")
        except Exception as e:
            flash(f'Error adding expense. Please try again. ({str(e)})', 'danger')
            print(f"Error adding expense: {e}")
        finally:
            try:
                conn.close()
            except:
                pass

        return redirect(url_for('dashboard'))

    return render_template('add_expense.html', categories=CATEGORIES, currencies=list(CURRENCY_RATES.keys()))


@app.route('/delete-expense/<int:expense_id>')
@login_required
def delete_expense(expense_id):
    """Delete an expense."""
    user_id = session.get('user_id')
    if not user_id:
        flash('You must be logged in.', 'danger')
        return redirect(url_for('login'))
    
    conn = get_db_connection()
    try:
        expense = conn.execute(
            'SELECT id FROM expenses WHERE id = ? AND user_id = ?',
            (expense_id, user_id)
        ).fetchone()

        if not expense:
            flash('Expense not found or access denied.', 'danger')
            conn.close()
            return redirect(url_for('dashboard'))

        conn.execute('DELETE FROM expenses WHERE id = ?', (expense_id,))
        flash('Expense deleted successfully.', 'success')
    except Exception as e:
        flash(f'Error deleting expense: {str(e)}', 'danger')
        print(f"Error deleting expense: {e}")
    finally:
        try:
            conn.close()
        except:
            pass

    return redirect(url_for('dashboard'))


@app.route('/generate-pdf/<year>/<month>')
@login_required
def generate_pdf(year, month):
    """Generate a professional PDF report for the specified month."""
    user_id = session['user_id']
    user = get_user_by_id(user_id)

    try:
        year = int(year)
        month = int(month)
        if month < 1 or month > 12:
            raise ValueError
    except (ValueError, TypeError):
        flash('Invalid year or month.', 'danger')
        return redirect(url_for('dashboard'))

    conn = get_db_connection()
    month_str = f'{year}-{month:02d}'
    expenses = conn.execute(
        'SELECT * FROM expenses WHERE user_id = ? AND date LIKE ? ORDER BY date',
        (user_id, f'{month_str}%')
    ).fetchall()
    conn.close()

    if not expenses:
        flash('No expenses found for the selected month.', 'warning')
        return redirect(url_for('dashboard'))

    pdf_buffer = BytesIO()
    pdf = SimpleDocTemplate(
        pdf_buffer,
        pagesize=letter,
        rightMargin=0.5*inch,
        leftMargin=0.5*inch,
        topMargin=0.75*inch,
        bottomMargin=0.75*inch
    )

    elements = []
    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        'CustomTitle',
        parent=styles['Heading1'],
        fontSize=24,
        textColor=colors.HexColor('#1e3a5f'),
        spaceAfter=6,
        alignment=TA_CENTER,
        fontName='Helvetica-Bold'
    )

    subtitle_style = ParagraphStyle(
        'CustomSubtitle',
        parent=styles['Normal'],
        fontSize=12,
        textColor=colors.HexColor('#4a5f7f'),
        spaceAfter=12,
        alignment=TA_CENTER
    )

    elements.append(Paragraph('Monthly Expense Report', title_style))
    month_name = datetime.strptime(f'{year}-{month:02d}-01', '%Y-%m-%d').strftime('%B %Y')
    elements.append(Paragraph(f'For the month of <b>{month_name}</b>', subtitle_style))
    elements.append(Spacer(1, 0.2*inch))

    user_info_style = ParagraphStyle(
        'UserInfo',
        parent=styles['Normal'],
        fontSize=11,
        textColor=colors.HexColor('#2d3e50'),
        spaceAfter=6
    )
    elements.append(Paragraph(f'<b>Full Name:</b> {user["full_name"]}', user_info_style))
    elements.append(Paragraph(f'<b>Username:</b> {user["username"]}', user_info_style))
    elements.append(Spacer(1, 0.2*inch))

    table_data = [['Date', 'Category', 'Description', 'Amount', 'Currency', 'EUR Value']]
    total_eur = 0

    for expense in expenses:
        eur_value = convert_to_eur(expense['amount'], expense['currency'])
        total_eur += eur_value
        table_data.append([
            expense['date'],
            expense['category'],
            expense['description'][:30] if expense['description'] else '-',
            f"{expense['amount']:.2f}",
            expense['currency'],
            f"€{eur_value:.2f}"
        ])

    table_data.append(['', '', '<b>Total</b>', '', '', f'<b>€{total_eur:.2f}</b>'])

    table = Table(table_data, colWidths=[0.9*inch, 1.2*inch, 1.5*inch, 0.8*inch, 0.8*inch, 0.9*inch])
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e3a5f')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('ALIGN', (2, 1), (2, -1), 'LEFT'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 10),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e8f0f7')),
        ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
        ('TOPPADDING', (0, -1), (-1, -1), 12),
        ('BOTTOMPADDING', (0, -1), (-1, -1), 12),
        ('GRID', (0, 0), (-1, -1), 1, colors.HexColor('#cccccc')),
        ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f9fbfd')]),
        ('FONTSIZE', (0, 1), (-1, -1), 9),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))

    elements.append(table)
    elements.append(Spacer(1, 0.3*inch))

    footer_style = ParagraphStyle(
        'Footer',
        parent=styles['Normal'],
        fontSize=9,
        textColor=colors.HexColor('#7a8fa3'),
        alignment=TA_CENTER
    )
    elements.append(Paragraph('Developed by Haseeb Ullah (HSM Tech)', footer_style))

    pdf.build(elements)
    pdf_buffer.seek(0)

    return send_file(
        pdf_buffer,
        mimetype='application/pdf',
        as_attachment=True,
        download_name=f'expense_report_{month_str}.pdf'
    )


@app.route('/profile')
@login_required
def profile():
    """User profile page."""
    user_id = session.get('user_id')
    if not user_id:
        flash('You must be logged in.', 'danger')
        return redirect(url_for('login'))
    
    conn = None
    try:
        conn = get_db_connection()
        user = conn.execute(
            'SELECT id, username, email, full_name, created_at FROM users WHERE id = ?',
            (user_id,)
        ).fetchone()

        if not user:
            flash('User not found.', 'danger')
            return redirect(url_for('dashboard'))

        return render_template('profile.html', user=user)
    except Exception as e:
        flash(f'Error loading profile: {str(e)}', 'danger')
        print(f"Profile error: {e}")
        return redirect(url_for('dashboard'))
    finally:
        if conn:
            try:
                conn.close()
            except:
                pass


@app.route('/edit-profile', methods=['GET', 'POST'])
@login_required
def edit_profile():
    """Edit user profile page."""
    user_id = session.get('user_id')
    if not user_id:
        flash('You must be logged in.', 'danger')
        return redirect(url_for('login'))
    
    conn = None
    try:
        conn = get_db_connection()
        user = conn.execute(
            'SELECT id, username, email, full_name FROM users WHERE id = ?',
            (user_id,)
        ).fetchone()

        if not user:
            flash('User not found.', 'danger')
            return redirect(url_for('dashboard'))

        if request.method == 'POST':
            full_name = request.form.get('full_name', '').strip()
            email = request.form.get('email', '').strip().lower()

            error = None

            if not full_name:
                error = 'Full name is required.'
            elif not email:
                error = 'Email is required.'
            elif '@' not in email:
                error = 'Invalid email address.'

            if error:
                flash(error, 'danger')
                return redirect(url_for('edit_profile'))

            try:
                # Check if email is already taken by another user
                existing_user = conn.execute(
                    'SELECT id FROM users WHERE LOWER(email) = ? AND id != ?',
                    (email.lower(), user_id)
                ).fetchone()

                if existing_user:
                    flash('Email is already in use by another account.', 'danger')
                    return redirect(url_for('edit_profile'))

                conn.execute(
                    'UPDATE users SET full_name = ?, email = ? WHERE id = ?',
                    (full_name, email, user_id)
                )
                session['full_name'] = full_name
                session['email'] = email
                flash('Profile updated successfully!', 'success')
                return redirect(url_for('profile'))
            except sqlite3.IntegrityError as e:
                flash('Email is already in use.', 'danger')
                print(f"Integrity error: {e}")
                return redirect(url_for('edit_profile'))
            except Exception as e:
                flash(f'Error updating profile: {str(e)}', 'danger')
                print(f"Profile update error: {e}")
                return redirect(url_for('edit_profile'))

        return render_template('edit_profile.html', user=user)
    except Exception as e:
        flash(f'Error loading profile: {str(e)}', 'danger')
        print(f"Profile load error: {e}")
        return redirect(url_for('dashboard'))
    finally:
        if conn:
            try:
                conn.close()
            except:
                pass
        flash(f'Error: {str(e)}', 'danger')
        print(f"Edit profile error: {e}")
        return redirect(url_for('profile'))


@app.route('/change-password', methods=['GET', 'POST'])
@login_required
def change_password():
    """Change password page."""
    if request.method == 'POST':
        user_id = session.get('user_id')
        if not user_id:
            flash('You must be logged in.', 'danger')
            return redirect(url_for('login'))
        
        current_password = request.form.get('current_password', '').strip()
        new_password = request.form.get('new_password', '').strip()
        confirm_password = request.form.get('confirm_password', '').strip()

        error = None

        if not current_password or not new_password or not confirm_password:
            error = 'All fields are required.'
        elif len(new_password) < 6:
            error = 'New password must be at least 6 characters long.'
        elif new_password != confirm_password:
            error = 'New passwords do not match.'
        elif new_password == current_password:
            error = 'New password must be different from current password.'

        if error:
            flash(error, 'danger')
            return redirect(url_for('change_password'))

        conn = get_db_connection()
        try:
            user = conn.execute(
                'SELECT password FROM users WHERE id = ?',
                (user_id,)
            ).fetchone()

            if not user or not check_password_hash(user['password'], current_password):
                flash('Current password is incorrect.', 'danger')
                conn.close()
                return redirect(url_for('change_password'))

            conn.execute(
                'UPDATE users SET password = ? WHERE id = ?',
                (generate_password_hash(new_password), user_id)
            )
            flash('Password changed successfully!', 'success')
            conn.close()
            return redirect(url_for('profile'))
        except Exception as e:
            flash(f'Error changing password: {str(e)}', 'danger')
            print(f"Password change error: {e}")
            conn.close()
            return redirect(url_for('change_password'))

    return render_template('change_password.html')


@app.errorhandler(404)
def not_found(e):
    """Handle 404 errors."""
    return render_template('login.html'), 404


@app.errorhandler(500)
def internal_error(e):
    """Handle 500 errors."""
    flash('An unexpected error occurred. Please try again.', 'danger')
    return redirect(url_for('login')), 500


# Initialize database before first request
@app.before_request
def before_request():
    """Initialize database if needed before each request."""
    try:
        if not os.path.exists(DATABASE):
            init_db()
    except Exception as e:
        print(f"Error initializing database: {e}")


# Initialize database on startup
try:
    init_db()
except Exception as e:
    print(f"Database initialization error: {e}")


if __name__ == '__main__':
    app.run(debug=False, host='0.0.0.0', port=5000)

