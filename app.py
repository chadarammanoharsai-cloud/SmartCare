
import os
import sqlite3

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    session,
    flash
)
from werkzeug.security import check_password_hash

from database import create_database

app = Flask(__name__)

# Secure Session Secret Key
app.secret_key = os.environ.get(
    "SECRET_KEY",
    "local-demo-secret-key-change-before-deployment"
)

# Create database tables automatically
create_database()


# Database Connection
def get_db_connection():
    conn = sqlite3.connect("smartcare.db")
    conn.row_factory = sqlite3.Row
    return conn


# Doctor Information
doctors = [
    {
        "name": "Dr. Ravi Kumar",
        "specialization": "General Physician",
        "days": "Monday - Saturday",
        "time": "9:00 AM - 1:00 PM",
        "status": "Available"
    },
    {
        "name": "Dr. Priya Sharma",
        "specialization": "Cardiologist",
        "days": "Monday - Friday",
        "time": "10:00 AM - 2:00 PM",
        "status": "Available"
    },
    {
        "name": "Dr. Arun",
        "specialization": "Orthopedic",
        "days": "Tuesday - Saturday",
        "time": "9:00 AM - 12:00 PM",
        "status": "Not Available"
    }
]


# Home Page
@app.route("/")
def home():
    return render_template("index.html")


# Doctor Information
@app.route("/doctors")
def doctor_info():
    return render_template("doctors.html", doctors=doctors)


# Live OP Status
@app.route("/op-status")
def live_op_status():

    conn = get_db_connection()

    records = conn.execute(
        "SELECT * FROM op_status"
    ).fetchall()

    conn.close()

    return render_template(
        "op_status.html",
        op_status=records
    )


# Hospital Bed Availability
@app.route("/beds")
def bed_availability():

    conn = get_db_connection()

    records = conn.execute(
        "SELECT * FROM bed_availability"
    ).fetchall()

    conn.close()

    return render_template(
        "beds.html",
        beds=records
    )


# Medicine Scanner
@app.route("/medicine-scanner")
def medicine_scanner():
    return render_template("medicine_scanner.html")


# Staff Login
@app.route("/staff-login", methods=["GET", "POST"])
def staff_login():

    if request.method == "POST":

        username = request.form["username"]
        password = request.form["password"]

        conn = get_db_connection()

        staff = conn.execute(
            "SELECT * FROM staff WHERE username = ?",
            (username,)
        ).fetchone()

        conn.close()

        if staff and check_password_hash(
            staff["password"], password
        ):
            session["staff"] = username
            return redirect(url_for("staff_dashboard"))

        flash("Invalid username or password")

    return render_template("staff_login.html")


# Staff Dashboard
@app.route("/staff-dashboard")
def staff_dashboard():

    if "staff" not in session:
        return redirect(url_for("staff_login"))

    conn = get_db_connection()

    records = conn.execute(
        "SELECT * FROM op_status"
    ).fetchall()

    bed_records = conn.execute(
        "SELECT * FROM bed_availability"
    ).fetchall()

    conn.close()

    return render_template(
        "staff_dashboard.html",
        op_status=records,
        beds=bed_records
    )


# Staff Logout
@app.route("/logout")
def logout():

    session.pop("staff", None)

    return redirect(url_for("staff_login"))


# Update OP Details
@app.route("/update-op", methods=["POST"])
def update_op():

    if "staff" not in session:
        return redirect(url_for("staff_login"))

    doctor_name = request.form.get("doctor_name")
    status = request.form.get("status")

    try:
        waiting = int(request.form.get("waiting"))
        remaining = int(request.form.get("remaining"))

    except (ValueError, TypeError):
        flash("Please enter valid numbers.")
        return redirect(url_for("staff_dashboard"))

    allowed_statuses = [
        "OP Not Started",
        "OP Running",
        "OP Completed"
    ]

    if (
        status not in allowed_statuses
        or waiting < 0
        or remaining < 0
    ):
        flash("Invalid OP details.")
        return redirect(url_for("staff_dashboard"))

    conn = get_db_connection()

    doctor = conn.execute(
        "SELECT id FROM op_status WHERE doctor_name = ?",
        (doctor_name,)
    ).fetchone()

    if doctor:

        conn.execute("""
            UPDATE op_status
            SET status = ?, waiting = ?, remaining = ?
            WHERE doctor_name = ?
        """, (
            status,
            waiting,
            remaining,
            doctor_name
        ))

        conn.commit()
        flash("OP details updated successfully!")

    else:
        flash("Doctor not found.")

    conn.close()

    return redirect(url_for("staff_dashboard"))


# Update Bed Availability
@app.route("/update-beds", methods=["POST"])
def update_beds():

    if "staff" not in session:
        return redirect(url_for("staff_login"))

    bed_type = request.form.get("bed_type")

    try:
        available_beds = int(
            request.form.get("available_beds")
        )

    except (ValueError, TypeError):
        flash("Please enter a valid bed count.")
        return redirect(url_for("staff_dashboard"))

    conn = get_db_connection()

    bed = conn.execute(
        """
        SELECT total_beds
        FROM bed_availability
        WHERE bed_type = ?
        """,
        (bed_type,)
    ).fetchone()

    if not bed:

        flash("Bed category not found.")

    elif (
        available_beds < 0
        or available_beds > bed["total_beds"]
    ):

        flash(
            "Available beds must be between 0 and total beds."
        )

    else:

        conn.execute(
            """
            UPDATE bed_availability
            SET available_beds = ?
            WHERE bed_type = ?
            """,
            (available_beds, bed_type)
        )

        conn.commit()
        flash("Bed availability updated successfully!")

    conn.close()

    return redirect(url_for("staff_dashboard"))


# Run Application
if __name__ == "__main__":
    app.run(debug=False)
