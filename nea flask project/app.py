import os
import re
import io
import base64
import secrets
import smtplib
from email.mime.text import MIMEText
from datetime import date, timedelta
from functools import wraps

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

import mysql.connector
from flask import Flask, render_template, request, redirect, url_for, session, g
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = "change-this-secret-key"

MYSQL_CONFIG = {
    "host":       os.environ.get("MYSQL_HOST",     "localhost"),
    "port":       int(os.environ.get("MYSQL_PORT", 3306)),
    "user":       os.environ.get("MYSQL_USER",     "emission_user"),
    "password":   os.environ.get("MYSQL_PASSWORD", ""),
    "database":   os.environ.get("MYSQL_DB",       "emission_db"),
    "autocommit": True,
}

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_]{3,30}$")
GMAIL_USER     = os.environ.get("GMAIL_USER", "mariiaakhann@gmail.com")
GMAIL_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD", "lcpm jdxy gdcw izkp")

def get_db():
    if "db" not in g:
        try:
            g.db = mysql.connector.connect(**MYSQL_CONFIG)
        except mysql.connector.Error as e:
            raise RuntimeError(f"Database connection failed: {e}")
    return g.db


@app.teardown_appcontext
def close_db(_):
    db = g.pop("db", None)
    if db is not None:
        try:
            db.close()
        except Exception:
            pass


def query_one(sql, params=()):
    try:
        conn = get_db()
        cur = conn.cursor(dictionary=True)
        cur.execute(sql, params)
        row = cur.fetchone()
        cur.close()
        return row
    except mysql.connector.Error as e:
        raise RuntimeError(f"Query failed: {e}")


def query_all(sql, params=()):
    try:
        conn = get_db()
        cur = conn.cursor(dictionary=True)
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.close()
        return rows
    except mysql.connector.Error as e:
        raise RuntimeError(f"Query failed: {e}")


def execute(sql, params=()):
    try:
        conn = get_db()
        cur = conn.cursor()
        cur.execute(sql, params)
        conn.commit()
        last_id = cur.lastrowid
        cur.close()
        return int(last_id) if last_id else 0
    except mysql.connector.Error as e:
        raise RuntimeError(f"Execute failed: {e}")


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def validate_signup(username, email, password):
    if not USERNAME_RE.match(username):
        return "Username must be 3-30 chars (letters, numbers, underscore)."
    if "@" not in email or len(email) > 256:
        return "Please enter a valid email."
    if len(password) < 8:
        return "Password must be at least 8 characters."
    return None


@app.route("/", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        identifier = (request.form.get("username") or "").strip()
        password   = request.form.get("password") or ""

        try:
            row = query_one(
                "SELECT UserID, Username, Password FROM Users WHERE Username = %s OR Email = %s",
                (identifier, identifier),
            )
        except RuntimeError:
            return render_template("home.html", error="Could not connect to the database. Please try again.")

        if not row or not check_password_hash(row["Password"], password):
            return render_template("home.html", error="Invalid username/email or password.")

        session.clear()
        session["user_id"]  = int(row["UserID"])
        session["username"] = str(row["Username"])
        return redirect(url_for("welcome"))

    return render_template("home.html")


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        email    = (request.form.get("email")    or "").strip()
        password = request.form.get("password")         or ""
        confirm  = request.form.get("confirm_password") or ""

        if password != confirm:
            return render_template("signup.html", error="Passwords do not match.")

        err = validate_signup(username, email, password)
        if err:
            return render_template("signup.html", error=err)

        try:
            exists = query_one(
                "SELECT 1 FROM Users WHERE Username = %s OR Email = %s",
                (username, email),
            )
            if exists:
                return render_template("signup.html", error="Username or email already taken.")

            password_hash = generate_password_hash(password)
            user_id = execute(
                "INSERT INTO Users (Username, Password, Email) VALUES (%s, %s, %s)",
                (username, password_hash, email),
            )
        except RuntimeError:
            return render_template("signup.html", error="Could not create account. Please try again.")

        session.clear()
        session["user_id"]  = user_id
        session["username"] = username
        return redirect(url_for("welcome"))

    return render_template("signup.html")


@app.route("/welcome")
@login_required
def welcome():
    return render_template("welcome.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/log_activity", methods=["GET", "POST"])
@login_required
def log_activity():
    try:
        factors = query_all("""
            SELECT ef.FactorID, ef.ActivityName, ef.FactorValue,
                   ef.PortionSize, ef.AvgSpeed,
                   c.CategoryName, u.UnitName
            FROM EmissionFactors ef
            JOIN Category c ON ef.CategoryID = c.CategoryID
            JOIN Unit     u ON ef.UnitID     = u.UnitID
            ORDER BY c.CategoryName, ef.ActivityName
        """)
    except RuntimeError:
        factors = []

    if request.method == "POST":
        factor_id       = request.form.get("factor_id")
        amount          = request.form.get("amount")
        time_unit       = request.form.get("time_unit", "hours")
        food_entry_type = request.form.get("food_entry_type", "portion")
        date_logged     = request.form.get("date_logged")

        if not factor_id or not amount or not date_logged:
            return render_template("log_activity.html", factors=factors,
                                   today=date.today().isoformat(),
                                   error="Please fill in all fields.")
        try:
            amount = float(amount)
        except ValueError:
            return render_template("log_activity.html", factors=factors,
                                   today=date.today().isoformat(),
                                   error="Invalid amount entered.")

        factor = next((f for f in factors if str(f["FactorID"]) == str(factor_id)), None)
        if not factor:
            return render_template("log_activity.html", factors=factors,
                                   today=date.today().isoformat(),
                                   error="Invalid activity selected.")

        category      = factor["CategoryName"]
        factor_value  = float(factor["FactorValue"])
        portion_size  = float(factor["PortionSize"]) if factor["PortionSize"] else None
        avg_speed     = float(factor["AvgSpeed"])    if factor["AvgSpeed"]    else None
        unit_name     = factor["UnitName"]
        activity_name = factor["ActivityName"]

        if category == "Transport":
            hours           = amount if time_unit == "hours" else amount / 60
            distance_km     = hours * avg_speed
            quantity        = round(distance_km, 3)
            total_emissions = round(distance_km * factor_value, 5)

        elif category == "Food":
            if food_entry_type == "portion" and portion_size:
                quantity_kg = amount * portion_size
            else:
                quantity_kg = amount
            quantity        = round(quantity_kg, 3)
            total_emissions = round(quantity_kg * factor_value, 5)

        else:
            quantity        = round(amount, 3)
            total_emissions = round(amount * factor_value, 5)

        try:
            execute(
                "INSERT INTO ActivityLog (UserID, FactorID, Quantity, TotalEmissions, DateLogged) VALUES (%s, %s, %s, %s, %s)",
                (session["user_id"], factor_id, quantity, total_emissions, date_logged),
            )
        except RuntimeError:
            return render_template("log_activity.html", factors=factors,
                                   today=date.today().isoformat(),
                                   error="Failed to save activity. Please try again.")

        return render_template("result.html",
                               activity_name=activity_name,
                               category_name=category,
                               date_logged=date_logged,
                               entered_amount=amount,
                               stored_quantity=quantity,
                               unit_name=unit_name,
                               total_emissions=total_emissions)

    return render_template("log_activity.html", factors=factors, today=date.today().isoformat())


@app.route("/view_emissions")
@login_required
def view_emissions():
    user_id = session["user_id"]
    period = request.args.get("period", "daily")

    NATIONAL_DAILY_AVERAGES = {
        "Transport":    3100 / 365,
        "Food":         2800 / 365,
        "Energy Usage": 2200 / 365,
    }

    if period == "weekly":
        national_ref = sum(NATIONAL_DAILY_AVERAGES.values()) * 7
        period_label = "Weekly"
        national_label = "UK weekly avg (DEFRA 2022)"
    elif period == "monthly":
        national_ref = sum(NATIONAL_DAILY_AVERAGES.values()) * 30.4
        period_label = "Monthly"
        national_label = "UK monthly avg (DEFRA 2022)"
    else:
        national_ref = sum(NATIONAL_DAILY_AVERAGES.values())
        period_label = "Daily"
        national_label = "UK daily avg (DEFRA 2022)"

    if period == "weekly":
        date_expr = "DATE_FORMAT(DateLogged, '%Y - Week %u')"
    elif period == "monthly":
        date_expr = "DATE_FORMAT(DateLogged, '%b %Y')"
    else:
        date_expr = "DATE_FORMAT(DateLogged, '%Y-%m-%d')"

    try:
        daily_data = query_all(f"""
            SELECT {date_expr} AS Period,
                   ROUND(SUM(TotalEmissions), 3) AS DailyTotal
            FROM ActivityLog
            WHERE UserID = %s AND deleted = 0
            GROUP BY Period
            ORDER BY MIN(DateLogged) ASC
        """, (user_id,))
    except RuntimeError:
        daily_data = []

    try:
        category_data = query_all("""
            SELECT c.CategoryName, ROUND(SUM(al.TotalEmissions), 3) AS CategoryTotal
            FROM ActivityLog al
            JOIN EmissionFactors ef ON al.FactorID = ef.FactorID
            JOIN Category c ON ef.CategoryID = c.CategoryID
            WHERE al.UserID = %s AND al.deleted = 0
            GROUP BY c.CategoryName
        """, (user_id,))
    except RuntimeError:
        category_data = []

    try:
        log_entries = query_all("""
            SELECT al.LogID, ef.ActivityName, c.CategoryName,
                   al.Quantity, al.TotalEmissions, al.DateLogged
            FROM ActivityLog al
            JOIN EmissionFactors ef ON al.FactorID = ef.FactorID
            JOIN Category c ON ef.CategoryID = c.CategoryID
            WHERE al.UserID = %s AND al.deleted = 0
            ORDER BY al.DateLogged DESC, al.LogID DESC
        """, (user_id,))
    except RuntimeError:
        log_entries = []

    bar_chart_url = None
    if daily_data:
        dates = [str(row["Period"]) for row in daily_data]
        totals = [float(row["DailyTotal"]) for row in daily_data]

        fig, ax = plt.subplots(figsize=(10, 4), facecolor='#0b0b12')
        ax.set_facecolor('#0b0b12')
        ax.bar(dates, totals, color='#7c3aed', edgecolor='#a78bfa', linewidth=0.5)

        ax.axhline(y=national_ref, color='#f59e0b', linestyle='--',
                   linewidth=1.4, label=national_label)
        ax.legend(facecolor='#1a1a2e', edgecolor='#2a2a3a',
                  labelcolor='#f59e0b', fontsize=9, loc='lower right')

        ax.set_xlabel("Period", color='#999999', fontsize=11)
        ax.set_ylabel("kg CO\u2082e", color='#999999', fontsize=11)
        ax.set_title(f"{period_label} CO\u2082 Emissions", color='#ebebeb', fontsize=14, pad=15)
        ax.tick_params(colors='#999999', labelsize=9)
        for spine in ['bottom', 'left']:
            ax.spines[spine].set_color('#2a2a3a')
        ax.spines['top'].set_visible(False)
        ax.spines['right'].set_visible(False)
        plt.xticks(rotation=45, ha='right')
        plt.tight_layout()

        buf = io.BytesIO()
        plt.savefig(buf, format='png', facecolor='#0b0b12', dpi=120)
        buf.seek(0)
        bar_chart_url = "data:image/png;base64," + base64.b64encode(buf.read()).decode('utf-8')
        plt.close()

    pie_labels = [row["CategoryName"] for row in category_data]
    pie_values = [float(row["CategoryTotal"]) for row in category_data]

    uk_annual = {"Transport": 3100, "Food": 2800, "Energy Usage": 2200}
    comparison = []
    for row in category_data:
        cat = row["CategoryName"]
        if cat in uk_annual:
            user_total = float(row["CategoryTotal"])
            nat = uk_annual[cat]
            comparison.append({
                "category": cat,
                "user_total": user_total,
                "national_annual": nat,
                "difference": round(user_total - nat, 1),
            })

    return render_template("view_emissions.html",
                           bar_chart_url=bar_chart_url,
                           pie_labels=pie_labels,
                           pie_values=pie_values,
                           period=period,
                           comparison=comparison,
                           log_entries=log_entries)


@app.route("/delete_entry/<int:entry_id>", methods=["POST"])
@login_required
def delete_entry(entry_id):
    try:
        execute(
            "UPDATE ActivityLog SET deleted = 1, deleted_at = NOW() WHERE LogID = %s AND UserID = %s",
            (entry_id, session["user_id"]),
        )
    except RuntimeError:
        pass
    return redirect(url_for("view_emissions"))


@app.route("/recently_deleted")
@login_required
def recently_deleted():
    try:
        entries = query_all("""
            SELECT al.LogID, ef.ActivityName, c.CategoryName,
                   al.TotalEmissions, al.DateLogged, al.deleted_at
            FROM ActivityLog al
            JOIN EmissionFactors ef ON al.FactorID = ef.FactorID
            JOIN Category c ON ef.CategoryID = c.CategoryID
            WHERE al.UserID = %s
              AND al.deleted = 1
              AND al.deleted_at >= NOW() - INTERVAL 30 DAY
            ORDER BY al.deleted_at DESC
        """, (session["user_id"],))
    except RuntimeError:
        entries = []

    return render_template("recently_deleted.html", entries=entries)


@app.route("/restore_entry/<int:entry_id>", methods=["POST"])
@login_required
def restore_entry(entry_id):
    try:
        execute(
            "UPDATE ActivityLog SET deleted = 0, deleted_at = NULL WHERE LogID = %s AND UserID = %s",
            (entry_id, session["user_id"]),
        )
    except RuntimeError:
        pass
    return redirect(url_for("recently_deleted"))


@app.route("/tips")
@login_required
def tips():
    user_id = session["user_id"]
    debug_error = None

    try:
        top_category = query_one("""
            SELECT c.CategoryName, c.CategoryID, ROUND(SUM(al.TotalEmissions), 3) AS Total
            FROM ActivityLog al
            JOIN EmissionFactors ef ON al.FactorID = ef.FactorID
            JOIN Category c ON ef.CategoryID = c.CategoryID
            WHERE al.UserID = %s AND al.deleted = 0
            GROUP BY c.CategoryID, c.CategoryName
            ORDER BY Total DESC
            LIMIT 1
        """, (user_id,))

        favourite_category = query_one("""
            SELECT t.CategoryID, COUNT(*) AS Likes
            FROM TipFeedback tf
            JOIN Tips t ON tf.TipID = t.TipID
            WHERE tf.UserID = %s AND tf.Rating = 'positive' AND t.CategoryID IS NOT NULL
            GROUP BY t.CategoryID
            ORDER BY Likes DESC
            LIMIT 1
        """, (user_id,))

        if top_category and favourite_category:
            tips_list = query_all("""
                SELECT t.TipID, t.TipMessage, c.CategoryName
                FROM Tips t
                LEFT JOIN Category c ON t.CategoryID = c.CategoryID
                WHERE t.CategoryID = %s OR t.CategoryID = %s OR t.CategoryID IS NULL
                ORDER BY RAND()
            """, (top_category["CategoryID"], favourite_category["CategoryID"]))
        elif top_category:
            tips_list = query_all("""
                SELECT t.TipID, t.TipMessage, c.CategoryName
                FROM Tips t
                LEFT JOIN Category c ON t.CategoryID = c.CategoryID
                WHERE t.CategoryID = %s OR t.CategoryID IS NULL
                ORDER BY RAND()
            """, (top_category["CategoryID"],))
        else:
            tips_list = query_all("""
                SELECT t.TipID, t.TipMessage, c.CategoryName
                FROM Tips t
                LEFT JOIN Category c ON t.CategoryID = c.CategoryID
                ORDER BY RAND()
            """)

    except Exception as e:
        tips_list    = []
        top_category = None
        debug_error  = str(e)

    return render_template("tips.html", tips=tips_list, top_category=top_category, debug_error=debug_error)


@app.route("/rate_tip", methods=["POST"])
@login_required
def rate_tip():
    user_id = session["user_id"]
    tip_id  = request.form.get("tip_id")
    rating  = request.form.get("rating")

    if not tip_id or rating not in ("positive", "negative"):
        return redirect(url_for("tips"))

    try:
        existing = query_one("""
            SELECT FeedbackID
            FROM TipFeedback
            WHERE UserID = %s AND TipID = %s
        """, (user_id, tip_id))

        if existing:
            execute("""
                UPDATE TipFeedback
                SET Rating = %s
                WHERE UserID = %s AND TipID = %s
            """, (rating, user_id, tip_id))
        else:
            execute("""
                INSERT INTO TipFeedback (UserID, TipID, Rating)
                VALUES (%s, %s, %s)
            """, (user_id, tip_id, rating))

    except RuntimeError:
        pass

    return redirect(url_for("tips"))


@app.route("/leaderboard")
@login_required
def leaderboard():
    try:
        rankings = query_all("""
            SELECT u.Username,
                   ROUND(SUM(al.TotalEmissions), 3) AS TotalEmissions,
                   RANK() OVER (ORDER BY SUM(al.TotalEmissions) ASC) AS RankPosition
            FROM ActivityLog al
            JOIN Users u ON al.UserID = u.UserID
            WHERE al.deleted = 0
            GROUP BY al.UserID, u.Username
            ORDER BY RankPosition ASC
        """)
    except RuntimeError:
        rankings = []

    return render_template("leaderboard.html",
                           rankings=rankings,
                           current_username=session.get("username"))
@app.route("/forgot_account", methods=["GET", "POST"])
def forgot_account():
    if request.method == "POST":
        email = (request.form.get("email") or "").strip()

        try:
            user = query_one("SELECT UserID FROM Users WHERE Email = %s", (email,))
        except RuntimeError:
            return render_template("forgot_account.html", error="Database error. Please try again.")

        # Always show the same success message whether the email exists or not.
        # This prevents attackers from finding out which emails are registered.
        if user:
            token = secrets.token_urlsafe(32)
            expires_at = datetime.now() + timedelta(hours=1)

            try:
                execute(
                    "INSERT INTO PasswordResetTokens (UserID, Token, ExpiresAt) VALUES (%s, %s, %s)",
                    (user["UserID"], token, expires_at),
                )
            except RuntimeError:
                return render_template("forgot_account.html", error="Could not generate reset link. Please try again.")

            reset_url = request.host_url.rstrip("/") + url_for("reset_password", token=token)

            msg = MIMEText(
                f"Hello,\n\n"
                f"We received a request to reset the password for your Carbon Footprint Tracker account.\n\n"
                f"Click the link below to set a new password. This link expires in 1 hour.\n\n"
                f"{reset_url}\n\n"
                f"If you did not request this, you can safely ignore this email.\n"
            )
            msg["Subject"] = "Password Reset — Carbon Footprint Tracker"
            msg["From"]    = GMAIL_USER
            msg["To"]      = email

            try:
                with smtplib.SMTP("smtp.gmail.com", 587) as server:
                    server.starttls()
                    server.login(GMAIL_USER, GMAIL_PASSWORD)
                    server.sendmail(GMAIL_USER, email, msg.as_string())
            except Exception:
                return render_template("forgot_account.html", error="Could not send email. Please check your email settings.")

        return render_template(
            "forgot_account.html",
            success="If that email is registered, a reset link has been sent. Check your inbox."
        )

    return render_template("forgot_account.html")


@app.route("/reset_password/<token>", methods=["GET", "POST"])
def reset_password(token):
    try:
        record = query_one(
            """
            SELECT TokenID, UserID FROM PasswordResetTokens
            WHERE Token = %s AND Used = 0 AND ExpiresAt > NOW()
            """,
            (token,),
        )
    except RuntimeError:
        return render_template("reset_password.html", invalid=True)

    if not record:
        return render_template("reset_password.html", invalid=True)

    if request.method == "POST":
        password = request.form.get("password") or ""
        confirm  = request.form.get("confirm_password") or ""

        if password != confirm:
            return render_template("reset_password.html", error="Passwords do not match.")
        if len(password) < 8:
            return render_template("reset_password.html", error="Password must be at least 8 characters.")

        new_hash = generate_password_hash(password)

        try:
            execute("UPDATE Users SET Password = %s WHERE UserID = %s",
                    (new_hash, record["UserID"]))
            execute("UPDATE PasswordResetTokens SET Used = 1 WHERE TokenID = %s",
                    (record["TokenID"],))
        except RuntimeError:
            return render_template("reset_password.html", error="Could not update password. Please try again.")

        return redirect(url_for("login"))

    return render_template("reset_password.html")

if __name__ == "__main__":
    app.run(debug=True)