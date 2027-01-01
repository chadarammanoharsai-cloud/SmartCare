import os
import re
import sqlite3
import secrets
import json
import uuid
import urllib.request
import urllib.parse
import urllib.error
import atexit

from pathlib import Path
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo
from functools import wraps

from flask import (
    Flask, render_template, request,
    redirect, url_for, session, flash, jsonify,
    send_file, abort
)

from werkzeug.security import (
    check_password_hash,
    generate_password_hash
)

from apscheduler.schedulers.background import BackgroundScheduler

from database import create_database


app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
print("SMARTCARE TEMPLATE FOLDER:", app.template_folder)
print("SMARTCARE APP LOCATION:", app.root_path)

app.secret_key = os.environ.get(
    "SECRET_KEY",
    "local-demo-secret-key-change-before-deployment"
)

app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024

SMARTCARE_QR_TOKEN = os.environ.get(
    "SMARTCARE_QR_TOKEN",
    "SMARTCARE-HOSPITAL-2026"
)

RXNORM_API = "https://rxnav.nlm.nih.gov/REST"
INDIA_TZ = ZoneInfo("Asia/Kolkata")

# Private medicine image storage.
# These images are NOT stored in the public static folder.
MEDICINE_UPLOAD_FOLDER = (
    Path(app.instance_path) / "medicine_uploads"
)

MEDICINE_UPLOAD_FOLDER.mkdir(
    parents=True,
    exist_ok=True
)

MAX_MEDICINE_IMAGE_SIZE = 5 * 1024 * 1024

ALLOWED_IMAGE_SIGNATURES = {
    "jpg": [
        b"\xff\xd8\xff"
    ],
    "jpeg": [
        b"\xff\xd8\xff"
    ],
    "png": [
        b"\x89PNG\r\n\x1a\n"
    ],
    "webp": [
        b"RIFF"
    ]
}


# --------------------------------------------------
# Database Connection
# --------------------------------------------------

def get_db_connection():
    conn = sqlite3.connect("smartcare.db")
    conn.row_factory = sqlite3.Row
    return conn


def india_now():
    return datetime.now(INDIA_TZ)


# --------------------------------------------------
# Private Medicine Image Helpers
# --------------------------------------------------

def validate_medicine_image(uploaded_file):

    if not uploaded_file or not uploaded_file.filename:
        return False, "Please select an image."

    uploaded_file.stream.seek(0, os.SEEK_END)
    file_size = uploaded_file.stream.tell()
    uploaded_file.stream.seek(0)

    if file_size <= 0:
        return False, "Selected image is empty."

    if file_size > MAX_MEDICINE_IMAGE_SIZE:
        return False, "Each medicine image must be below 5 MB."

    header = uploaded_file.stream.read(12)
    uploaded_file.stream.seek(0)

    is_valid = False
    extension = None

    if header.startswith(b"\xff\xd8\xff"):
        is_valid = True
        extension = "jpg"

    elif header.startswith(b"\x89PNG\r\n\x1a\n"):
        is_valid = True
        extension = "png"

    elif (
        header.startswith(b"RIFF")
        and header[8:12] == b"WEBP"
    ):
        is_valid = True
        extension = "webp"

    if not is_valid:
        return False, "Only valid JPG, PNG or WEBP images are allowed."

    return True, extension


def save_private_medicine_image(uploaded_file):

    if not uploaded_file or not uploaded_file.filename:
        return None

    valid, result = validate_medicine_image(uploaded_file)

    if not valid:
        raise ValueError(result)

    extension = result

    unique_filename = (
        str(uuid.uuid4()) + "." + extension
    )

    destination = MEDICINE_UPLOAD_FOLDER / unique_filename

    uploaded_file.save(destination)

    return unique_filename


def delete_private_medicine_image(filename):

    if not filename:
        return

    # Only allow generated UUID image filenames.
    if not re.fullmatch(
        r"[a-f0-9-]{36}\.(jpg|png|webp)",
        filename,
        re.IGNORECASE
    ):
        return

    image_path = MEDICINE_UPLOAD_FOLDER / filename

    try:
        if image_path.is_file():
            image_path.unlink()

    except OSError:
        app.logger.exception(
            "Unable to delete medicine image: %s",
            filename
        )


# --------------------------------------------------
# Medicine Reminder Table
# --------------------------------------------------

def create_medicine_reminders_table():

    conn = get_db_connection()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS medicine_reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            medicine_name TEXT NOT NULL,
            dosage TEXT,
            period TEXT NOT NULL,
            reminder_time TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    conn.commit()
    conn.close()


# --------------------------------------------------
# Patient Database Setup and Migration
# --------------------------------------------------

def initialize_patient_privacy():

    conn = get_db_connection()

    try:

        conn.execute("""
            CREATE TABLE IF NOT EXISTS patients (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                username TEXT NOT NULL UNIQUE,
                password TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        for table in [
            "medicine_reminders",
            "medicine_history"
        ]:

            table_exists = conn.execute("""
                SELECT name
                FROM sqlite_master
                WHERE type = 'table' AND name = ?
            """, (table,)).fetchone()

            if not table_exists:
                continue

            columns = [
                row["name"]
                for row in conn.execute(
                    f"PRAGMA table_info({table})"
                ).fetchall()
            ]

            if "patient_id" not in columns:
                conn.execute(
                    f"ALTER TABLE {table} "
                    f"ADD COLUMN patient_id INTEGER"
                )

            if table == "medicine_history":

                migrations = {
                    "expiry_date": "TEXT",
                    "expiry_status": "TEXT",
                    "front_image": "TEXT",
                    "back_image": "TEXT",
                    "uses": "TEXT"
                }

                for column, column_type in migrations.items():

                    if column not in columns:
                        conn.execute(
                            f"ALTER TABLE medicine_history "
                            f"ADD COLUMN {column} {column_type}"
                        )

        conn.commit()

        print(
            "Patient Privacy Database Updated Successfully!"
        )

    except sqlite3.Error:

        conn.rollback()

        app.logger.exception(
            "Patient privacy database migration failed"
        )

        raise

    finally:
        conn.close()
        # --------------------------------------------------
# Doctor Management Database
# --------------------------------------------------

def initialize_doctor_management():
    conn = get_db_connection()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS doctors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            specialization TEXT NOT NULL,
            days TEXT NOT NULL,
            time TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Available',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS op_status (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doctor_name TEXT NOT NULL UNIQUE,
            status TEXT DEFAULT 'OP Not Started',
            waiting INTEGER DEFAULT 0,
            remaining INTEGER DEFAULT 0
        )
    """)

    default_doctors = [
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

    for doctor in default_doctors:
        conn.execute("""
            INSERT OR IGNORE INTO doctors
            (name, specialization, days, time, status)
            VALUES (?, ?, ?, ?, ?)
        """, (
            doctor["name"],
            doctor["specialization"],
            doctor["days"],
            doctor["time"],
            doctor["status"]
        ))

        conn.execute("""
            INSERT OR IGNORE INTO op_status
            (doctor_name, status, waiting, remaining)
            VALUES (?, 'OP Not Started', 0, 0)
        """, (doctor["name"],))

    conn.commit()
    conn.close()


# --------------------------------------------------
# Appointment Database Setup
# --------------------------------------------------

def initialize_appointments():
    conn = get_db_connection()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS appointments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            doctor_id INTEGER NOT NULL,
            doctor_name TEXT NOT NULL,
            appointment_date TEXT NOT NULL,
            appointment_time TEXT NOT NULL,
            status TEXT DEFAULT 'Booked',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS
        unique_active_doctor_slot
        ON appointments (
            doctor_id,
            appointment_date,
            appointment_time
        )
        WHERE status = 'Booked'
    """)

    conn.commit()
    conn.close()


# --------------------------------------------------
# Online / Offline OP Allocation Database
# --------------------------------------------------

def initialize_op_slot_allocations():
    conn = get_db_connection()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS op_slot_allocations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doctor_id INTEGER NOT NULL,
            doctor_name TEXT NOT NULL,
            allocation_date TEXT NOT NULL,
            total_slots INTEGER NOT NULL,
            offline_slots INTEGER NOT NULL,
            online_slots INTEGER NOT NULL,
            release_time TEXT NOT NULL DEFAULT '08:00',
            released INTEGER NOT NULL DEFAULT 0,
            created_at TEXT,
            updated_at TEXT,
            UNIQUE (doctor_id, allocation_date),
            CHECK (total_slots >= 0),
            CHECK (offline_slots >= 0),
            CHECK (online_slots >= 0),
            CHECK (total_slots = offline_slots + online_slots)
        )
    """)

    conn.commit()
    conn.close()


# --------------------------------------------------
# Login Protection
# --------------------------------------------------

def patient_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):

        if "patient_id" not in session:

            if request.path.startswith("/api/"):
                return jsonify({
                    "success": False,
                    "message": "Patient login expired. Please login again.",
                    "results": [],
                    "slots": []
                }), 401

            flash("Please login to access this feature.")
            return redirect(url_for("patient_login"))

        return function(*args, **kwargs)

    return wrapper


def staff_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):

        if "staff" not in session:
            flash("Staff login is required.")
            return redirect(url_for("staff_login"))

        return function(*args, **kwargs)

    return wrapper


# --------------------------------------------------
# RxNorm Helper Functions
# --------------------------------------------------

def rxnorm_get_json(endpoint, params):

    query = urllib.parse.urlencode(params)

    api_url = RXNORM_API + "/" + endpoint + "?" + query

    api_request = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": "SmartCare-Medicine-Scanner/1.0",
            "Accept": "application/json"
        }
    )

    with urllib.request.urlopen(
        api_request,
        timeout=15
    ) as response:

        return json.loads(
            response.read().decode("utf-8")
        )


def rxnorm_exact_search(search_term):

    api_data = rxnorm_get_json(
        "drugs.json",
        {"name": search_term}
    )

    concept_groups = (
        api_data.get("drugGroup", {}).get("conceptGroup") or []
    )

    results = []

    for group in concept_groups:

        for concept in group.get("conceptProperties") or []:

            results.append({
                "rxcui": concept.get("rxcui", ""),
                "name": concept.get("name", ""),
                "synonym": concept.get("synonym", ""),
                "type": concept.get("tty", ""),
                "match_type": "Exact"
            })

            if len(results) >= 20:
                return results

    return results


def rxnorm_approximate_search(search_term):

    api_data = rxnorm_get_json(
        "approximateTerm.json",
        {
            "term": search_term,
            "maxEntries": 10,
            "option": 1
        }
    )

    candidates = (
        api_data.get("approximateGroup", {}).get("candidate") or []
    )

    if isinstance(candidates, dict):
        candidates = [candidates]

    return [{
        "rxcui": item.get("rxcui", ""),
        "name": item.get("name", ""),
        "synonym": "",
        "type": item.get("tty", ""),
        "score": item.get("score", ""),
        "rank": item.get("rank", ""),
        "match_type": "Approximate"
    } for item in candidates]


# --------------------------------------------------
# Appointment Helper Functions
# --------------------------------------------------

def get_doctor_working_days(days_text):

    weekdays = {
        "monday": 0,
        "tuesday": 1,
        "wednesday": 2,
        "thursday": 3,
        "friday": 4,
        "saturday": 5,
        "sunday": 6
    }

    text = days_text.lower().strip()

    if "everyday" in text or "all days" in text:
        return set(range(7))

    range_match = re.search(
        r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
        r"\s*-\s*"
        r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday)",
        text
    )

    if range_match:

        start = weekdays[range_match.group(1)]
        end = weekdays[range_match.group(2)]

        if start <= end:
            return set(range(start, end + 1))

        return set(range(start, 7)) | set(range(0, end + 1))

    return {
        number
        for day, number in weekdays.items()
        if day in text
    }


def get_doctor_time_slots(time_text):

    match = re.search(
        r"(\d{1,2}:\d{2}\s*[APap][Mm])\s*-\s*"
        r"(\d{1,2}:\d{2}\s*[APap][Mm])",
        time_text
    )

    if not match:
        return []

    try:
        start_time = datetime.strptime(
            match.group(1).upper(), "%I:%M %p"
        )

        end_time = datetime.strptime(
            match.group(2).upper(), "%I:%M %p"
        )

    except ValueError:
        return []

    if end_time <= start_time:
        return []

    slots = []
    current = start_time

    while current + timedelta(minutes=30) <= end_time:

        slots.append(current.strftime("%I:%M %p"))

        current += timedelta(minutes=30)

    return slots


def get_default_release_time(doctor):

    """Return one hour before the doctor's OP start time."""

    match = re.search(
        r"(\d{1,2}:\d{2}\s*[APap][Mm])\s*-",
        doctor["time"]
    )

    if not match:
        return "08:00"

    try:
        start = datetime.strptime(
            match.group(1).upper(), "%I:%M %p"
        )

        release = start - timedelta(hours=1)

        return release.strftime("%H:%M")

    except ValueError:
        return "08:00"


def refresh_op_slot_release(allocation, conn):

    """
    Release unused online quota when the configured release time
    has arrived in India time. Existing bookings are not changed.
    """

    if not allocation or allocation["released"]:
        return allocation

    today = india_now().date()

    allocation_date = date.fromisoformat(
        allocation["allocation_date"]
    )

    if allocation_date > today:
        return allocation

    if allocation_date < today:
        should_release = True

    else:
        try:
            release_clock = datetime.strptime(
                allocation["release_time"], "%H:%M"
            ).time()

            should_release = india_now().time().replace(
                tzinfo=None
            ) >= release_clock

        except ValueError:
            should_release = False

    if should_release:

        conn.execute("""
            UPDATE op_slot_allocations
            SET released = 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
              AND released = 0
        """, (allocation["id"],))

        conn.commit()

        return conn.execute("""
            SELECT *
            FROM op_slot_allocations
            WHERE id = ?
        """, (allocation["id"],)).fetchone()

    return allocation


# --------------------------------------------------
# Automatic OP Slot Release Scheduler
# --------------------------------------------------

def release_due_op_slots():

    """
    Check allocations every 30 seconds.
    Release unused online quota after the configured time.
    Existing booked appointments remain unchanged.
    """

    conn = None

    try:

        conn = get_db_connection()

        today = india_now().date().isoformat()

        allocations = conn.execute("""
            SELECT *
            FROM op_slot_allocations
            WHERE allocation_date <= ?
              AND released = 0
        """, (today,)).fetchall()

        released_count = 0

        for allocation in allocations:

            updated_allocation = refresh_op_slot_release(
                allocation,
                conn
            )

            if (
                updated_allocation
                and updated_allocation["released"]
            ):

                released_count += 1

                app.logger.info(
                    "OP slots released: Doctor=%s, Date=%s",
                    allocation["doctor_name"],
                    allocation["allocation_date"]
                )

        if released_count:

            app.logger.info(
                "Automatic OP release completed. "
                "%s allocation(s) released.",
                released_count
            )

    except Exception:

        app.logger.exception(
            "Automatic OP slot release scheduler failed"
        )

    finally:

        if conn:
            conn.close()


# --------------------------------------------------
# Start Background Scheduler
# --------------------------------------------------

op_scheduler = BackgroundScheduler(
    timezone=INDIA_TZ
)


def start_op_scheduler():

    if op_scheduler.running:
        return

    op_scheduler.add_job(
        func=release_due_op_slots,
        trigger="interval",
        seconds=30,
        id="smartcare_op_slot_release",
        replace_existing=True,
        max_instances=1,
        coalesce=True
    )

    op_scheduler.start()

    app.logger.info(
        "SmartCare OP automatic release scheduler started."
    )


# --------------------------------------------------
# Get OP Allocation
# --------------------------------------------------

def get_op_allocation(doctor_id, selected_date, conn):

    allocation = conn.execute("""
        SELECT *
        FROM op_slot_allocations
        WHERE doctor_id = ?
          AND allocation_date = ?
    """, (
        doctor_id,
        selected_date.isoformat()
    )).fetchone()

    if allocation:
        allocation = refresh_op_slot_release(
            allocation,
            conn
        )

    return allocation


def get_online_booked_count(
    doctor_id,
    selected_date,
    conn
):

    row = conn.execute("""
        SELECT COUNT(*) AS total
        FROM appointments
        WHERE doctor_id = ?
          AND appointment_date = ?
          AND status = 'Booked'
    """, (
        doctor_id,
        selected_date.isoformat()
    )).fetchone()

    return row["total"] if row else 0


def get_available_appointment_slots(
    doctor,
    selected_date,
    conn
):

    working_days = get_doctor_working_days(
        doctor["days"]
    )

    if selected_date.weekday() not in working_days:
        return []

    all_slots = get_doctor_time_slots(
        doctor["time"]
    )

    booked = conn.execute("""
        SELECT appointment_time
        FROM appointments
        WHERE doctor_id = ?
          AND appointment_date = ?
          AND status = 'Booked'
    """, (
        doctor["id"],
        selected_date.isoformat()
    )).fetchall()

    booked_times = {
        row["appointment_time"]
        for row in booked
    }

    allocation = get_op_allocation(
        doctor["id"],
        selected_date,
        conn
    )

    if allocation:

        if allocation["released"]:
            return []

        online_slots = all_slots[
            :allocation["online_slots"]
        ]

    else:
        online_slots = all_slots

    available_slots = []

    for slot in online_slots:

        if slot in booked_times:
            continue

        if selected_date == india_now().date():

            slot_datetime = datetime.strptime(
                selected_date.isoformat() + " " + slot,
                "%Y-%m-%d %I:%M %p"
            )

            current_time = india_now().replace(
                tzinfo=None
            )

            if slot_datetime <= current_time:
                continue

        available_slots.append(slot)

    if allocation:

        online_booked = get_online_booked_count(
            doctor["id"],
            selected_date,
            conn
        )

        remaining_quota = max(
            0,
            allocation["online_slots"] - online_booked
        )

        available_slots = available_slots[
            :remaining_quota
        ]

    return available_slots
# --------------------------------------------------
# Home Page
# --------------------------------------------------

@app.route("/")
def home():
    print("TEMPLATE FILE:", app.jinja_env.get_template("index.html").filename)
    return render_template("index.html")


# --------------------------------------------------
# Patient Registration
# --------------------------------------------------

@app.route("/patient-register", methods=["GET", "POST"])
def patient_register():

    if request.method == "POST":

        full_name = request.form.get(
            "full_name", ""
        ).strip()

        username = request.form.get(
            "username", ""
        ).strip().lower()

        password = request.form.get("password", "")
        confirm_password = request.form.get(
            "confirm_password", ""
        )

        if not full_name or not username or not password:
            flash("Please fill in all required fields.")
            return redirect(url_for("patient_register"))

        if len(full_name) > 100 or len(username) > 50:
            flash("Name or username is too long.")
            return redirect(url_for("patient_register"))

        if len(password) < 8:
            flash("Password must contain at least 8 characters.")
            return redirect(url_for("patient_register"))

        if password != confirm_password:
            flash("Passwords do not match.")
            return redirect(url_for("patient_register"))

        conn = get_db_connection()

        try:

            conn.execute("""
                INSERT INTO patients
                (full_name, username, password)
                VALUES (?, ?, ?)
            """, (
                full_name,
                username,
                generate_password_hash(password)
            ))

            conn.commit()

            flash("Registration successful! Please login.")
            return redirect(url_for("patient_login"))

        except sqlite3.IntegrityError:
            flash("This username is already registered.")

        finally:
            conn.close()

    return render_template("patient_register.html")


# --------------------------------------------------
# Patient Login
# --------------------------------------------------

@app.route("/patient-login", methods=["GET", "POST"])
def patient_login():

    if request.method == "POST":

        username = request.form.get(
            "username", ""
        ).strip().lower()

        password = request.form.get("password", "")

        conn = get_db_connection()

        patient = conn.execute("""
            SELECT *
            FROM patients
            WHERE username = ?
        """, (username,)).fetchone()

        conn.close()

        if patient and check_password_hash(
            patient["password"], password
        ):

            session.clear()
            session["patient_id"] = patient["id"]
            session["patient_name"] = patient["full_name"]

            flash("Login successful!")

            return redirect(url_for("home"))

        flash("Invalid username or password.")

    return render_template("patient_login.html")


# --------------------------------------------------
# Patient Logout
# --------------------------------------------------

@app.route("/patient-logout")
def patient_logout():

    session.pop("patient_id", None)
    session.pop("patient_name", None)

    flash("You have logged out successfully.")

    return redirect(url_for("home"))


# --------------------------------------------------
# Doctor Information - Public
# --------------------------------------------------

@app.route("/doctors")
def doctor_info():

    conn = get_db_connection()

    records = conn.execute("""
        SELECT *
        FROM doctors
        ORDER BY id ASC
    """).fetchall()

    conn.close()

    return render_template(
        "doctors.html",
        doctors=records
    )


# --------------------------------------------------
# Live OP Status - Public
# --------------------------------------------------

@app.route("/op-status")
def live_op_status():

    conn = get_db_connection()

    records = conn.execute("""
        SELECT *
        FROM op_status
        ORDER BY id ASC
    """).fetchall()

    conn.close()

    return render_template(
        "op_status.html",
        op_status=records
    )


# --------------------------------------------------
# Hospital Bed Availability - Public
# --------------------------------------------------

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


# --------------------------------------------------
# Add Doctor - Staff Only
# --------------------------------------------------

@app.route("/add-doctor", methods=["POST"])
@staff_required
def add_doctor():

    name = request.form.get("name", "").strip()
    specialization = request.form.get(
        "specialization", ""
    ).strip()

    days = request.form.get("days", "").strip()
    time = request.form.get("time", "").strip()
    status = request.form.get("status", "").strip()

    allowed_statuses = [
        "Available",
        "Not Available",
        "On Leave"
    ]

    if not all([name, specialization, days, time, status]):
        flash("Please fill in all doctor details.")
        return redirect(url_for("staff_dashboard"))

    if (
        len(name) > 100
        or len(specialization) > 100
        or len(days) > 150
        or len(time) > 100
        or status not in allowed_statuses
    ):
        flash("Invalid doctor information.")
        return redirect(url_for("staff_dashboard"))

    conn = get_db_connection()

    try:

        conn.execute("""
            INSERT INTO doctors
            (name, specialization, days, time, status)
            VALUES (?, ?, ?, ?, ?)
        """, (
            name,
            specialization,
            days,
            time,
            status
        ))

        conn.execute("""
            INSERT INTO op_status
            (doctor_name, status, waiting, remaining)
            VALUES (?, 'OP Not Started', 0, 0)
        """, (name,))

        conn.commit()

        flash("New doctor added successfully!")

    except sqlite3.IntegrityError:

        conn.rollback()
        flash("A doctor with this name already exists.")

    except sqlite3.Error:

        conn.rollback()
        app.logger.exception("Doctor creation failed")
        flash("Unable to add doctor. Please try again.")

    finally:
        conn.close()

    return redirect(url_for("staff_dashboard"))


# --------------------------------------------------
# Edit Doctor - Staff Only
# --------------------------------------------------

@app.route("/edit-doctor/<int:doctor_id>", methods=["POST"])
@staff_required
def edit_doctor(doctor_id):

    name = request.form.get("name", "").strip()

    specialization = request.form.get(
        "specialization", ""
    ).strip()

    days = request.form.get("days", "").strip()
    time = request.form.get("time", "").strip()
    status = request.form.get("status", "").strip()

    allowed_statuses = [
        "Available",
        "Not Available",
        "On Leave"
    ]

    if not all([name, specialization, days, time, status]):
        flash("Please fill in all doctor details.")
        return redirect(url_for("staff_dashboard"))

    if (
        len(name) > 100
        or len(specialization) > 100
        or len(days) > 150
        or len(time) > 100
        or status not in allowed_statuses
    ):
        flash("Invalid doctor information.")
        return redirect(url_for("staff_dashboard"))

    conn = get_db_connection()

    try:

        doctor = conn.execute("""
            SELECT name
            FROM doctors
            WHERE id = ?
        """, (doctor_id,)).fetchone()

        if not doctor:
            flash("Doctor not found.")
            return redirect(url_for("staff_dashboard"))

        old_name = doctor["name"]

        conn.execute("""
            UPDATE doctors
            SET name = ?,
                specialization = ?,
                days = ?,
                time = ?,
                status = ?
            WHERE id = ?
        """, (
            name,
            specialization,
            days,
            time,
            status,
            doctor_id
        ))

        conn.execute("""
            UPDATE op_status
            SET doctor_name = ?
            WHERE doctor_name = ?
        """, (name, old_name))

        conn.execute("""
            UPDATE appointments
            SET doctor_name = ?
            WHERE doctor_id = ?
        """, (name, doctor_id))

        conn.execute("""
            UPDATE op_slot_allocations
            SET doctor_name = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE doctor_id = ?
        """, (name, doctor_id))

        conn.commit()

        flash("Doctor details updated successfully!")

    except sqlite3.IntegrityError:

        conn.rollback()
        flash("Another doctor already uses this name.")

    except sqlite3.Error:

        conn.rollback()
        app.logger.exception("Doctor update failed")
        flash("Unable to update doctor details.")

    finally:
        conn.close()

    return redirect(url_for("staff_dashboard"))


# --------------------------------------------------
# Delete Doctor - Staff Only
# --------------------------------------------------

@app.route("/delete-doctor/<int:doctor_id>", methods=["POST"])
@staff_required
def delete_doctor(doctor_id):

    conn = get_db_connection()

    try:

        doctor = conn.execute("""
            SELECT name
            FROM doctors
            WHERE id = ?
        """, (doctor_id,)).fetchone()

        if not doctor:
            flash("Doctor not found.")
            return redirect(url_for("staff_dashboard"))

        doctor_name = doctor["name"]

        conn.execute("""
            DELETE FROM op_status
            WHERE doctor_name = ?
        """, (doctor_name,))

        conn.execute("""
            DELETE FROM op_slot_allocations
            WHERE doctor_id = ?
        """, (doctor_id,))

        conn.execute("""
            DELETE FROM doctors
            WHERE id = ?
        """, (doctor_id,))

        conn.commit()

        flash("Doctor deleted successfully!")

    except sqlite3.Error:

        conn.rollback()
        app.logger.exception("Doctor deletion failed")
        flash("Unable to delete doctor. Please try again.")

    finally:
        conn.close()

    return redirect(url_for("staff_dashboard"))


# --------------------------------------------------
# Save Daily OP Allocation - Staff Only
# --------------------------------------------------

@app.route("/save-op-allocation", methods=["POST"])
@staff_required
def save_op_allocation():

    doctor_id = request.form.get(
        "doctor_id", type=int
    )

    allocation_date = request.form.get(
        "allocation_date", ""
    ).strip()

    try:

        total_slots = int(request.form.get("total_slots", ""))
        offline_slots = int(request.form.get("offline_slots", ""))
        online_slots = int(request.form.get("online_slots", ""))

    except (ValueError, TypeError):

        flash("Please enter valid slot numbers.")
        return redirect(url_for("staff_dashboard"))

    release_time = request.form.get(
        "release_time", ""
    ).strip()

    try:

        selected_date = datetime.strptime(
            allocation_date, "%Y-%m-%d"
        ).date()

    except ValueError:

        flash("Please select a valid allocation date.")
        return redirect(url_for("staff_dashboard"))

    if not doctor_id:
        flash("Please select a doctor.")
        return redirect(url_for("staff_dashboard"))

    if (
        selected_date < india_now().date()
        or selected_date > india_now().date() + timedelta(days=90)
    ):

        flash("Allocation date must be within the next 90 days.")
        return redirect(url_for("staff_dashboard"))

    if (
        total_slots < 1
        or offline_slots < 0
        or online_slots < 0
        or total_slots != offline_slots + online_slots
    ):

        flash(
            "Total slots must equal Offline slots plus Online slots."
        )

        return redirect(url_for("staff_dashboard"))

    if not release_time:
        flash("Please enter the online slot release time.")
        return redirect(url_for("staff_dashboard"))

    try:
        datetime.strptime(release_time, "%H:%M")
    except ValueError:
        flash("Release time must be in HH:MM format.")
        return redirect(url_for("staff_dashboard"))

    conn = get_db_connection()

    try:

        doctor = conn.execute("""
            SELECT *
            FROM doctors
            WHERE id = ?
        """, (doctor_id,)).fetchone()

        if not doctor:
            flash("Doctor not found.")
            return redirect(url_for("staff_dashboard"))

        if selected_date.weekday() not in get_doctor_working_days(
            doctor["days"]
        ):

            flash("The selected doctor does not work on this date.")
            return redirect(url_for("staff_dashboard"))

        available_capacity = len(
            get_doctor_time_slots(doctor["time"])
        )

        if total_slots > available_capacity:

            flash(
                f"Total allocation cannot exceed the doctor's "
                f"{available_capacity} available 30-minute slots."
            )

            return redirect(url_for("staff_dashboard"))

        existing = conn.execute("""
            SELECT *
            FROM op_slot_allocations
            WHERE doctor_id = ?
              AND allocation_date = ?
        """, (
            doctor_id,
            allocation_date
        )).fetchone()

        already_booked = get_online_booked_count(
            doctor_id,
            selected_date,
            conn
        )

        if online_slots < already_booked:

            flash(
                f"There are already {already_booked} active online "
                f"bookings. Online quota cannot be lower than this."
            )

            return redirect(url_for("staff_dashboard"))

        if existing and existing["released"]:

            flash(
                "This day's online quota has already been released. "
                "A released allocation cannot be edited."
            )

            return redirect(url_for("staff_dashboard"))

        if selected_date == india_now().date():

            current_clock = india_now().strftime("%H:%M")

            if release_time <= current_clock:

                flash(
                    "Release time has already passed today. "
                    "Choose a future release time."
                )

                return redirect(url_for("staff_dashboard"))

        conn.execute("""
            INSERT INTO op_slot_allocations (
                doctor_id,
                doctor_name,
                allocation_date,
                total_slots,
                offline_slots,
                online_slots,
                release_time,
                released,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 0,
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            ON CONFLICT(doctor_id, allocation_date)
            DO UPDATE SET
                doctor_name = excluded.doctor_name,
                total_slots = excluded.total_slots,
                offline_slots = excluded.offline_slots,
                online_slots = excluded.online_slots,
                release_time = excluded.release_time,
                updated_at = CURRENT_TIMESTAMP
        """, (
            doctor_id,
            doctor["name"],
            allocation_date,
            total_slots,
            offline_slots,
            online_slots,
            release_time
        ))

        conn.commit()

        flash(
            f"OP allocation saved for {doctor['name']}: "
            f"{offline_slots} Offline and {online_slots} Online slots."
        )

    except sqlite3.Error:

        conn.rollback()
        app.logger.exception("OP allocation save failed")
        flash("Unable to save OP allocation.")

    finally:
        conn.close()

    return redirect(url_for("staff_dashboard"))


# --------------------------------------------------
# Doctor Appointment Booking - Patient Only
# --------------------------------------------------

@app.route("/book-appointment", methods=["GET", "POST"])
@patient_required
def book_appointment():

    conn = get_db_connection()

    doctors = conn.execute("""
        SELECT *
        FROM doctors
        WHERE status = 'Available'
        ORDER BY name ASC
    """).fetchall()

    if request.method == "POST":

        doctor_id = request.form.get(
            "doctor_id", ""
        ).strip()

        appointment_date = request.form.get(
            "appointment_date", ""
        ).strip()

        appointment_time = request.form.get(
            "appointment_time", ""
        ).strip()

        try:

            doctor_id = int(doctor_id)

            selected_date = datetime.strptime(
                appointment_date, "%Y-%m-%d"
            ).date()

        except (ValueError, TypeError):

            conn.close()

            flash("Please select a valid doctor and appointment date.")

            return redirect(url_for("book_appointment"))

        if (
            selected_date < india_now().date()
            or selected_date > india_now().date() + timedelta(days=90)
        ):

            conn.close()

            flash(
                "Appointments can be booked only within the next 90 days."
            )

            return redirect(url_for("book_appointment"))

        doctor = conn.execute("""
            SELECT *
            FROM doctors
            WHERE id = ?
              AND status = 'Available'
        """, (doctor_id,)).fetchone()

        if not doctor:

            conn.close()

            flash("Selected doctor is not available.")

            return redirect(url_for("book_appointment"))

        available_slots = get_available_appointment_slots(
            doctor,
            selected_date,
            conn
        )

        if appointment_time not in available_slots:

            conn.close()

            flash(
                "Selected appointment slot is unavailable. "
                "Please choose another."
            )

            return redirect(url_for("book_appointment"))

        try:

            conn.execute("""
                INSERT INTO appointments (
                    patient_id,
                    doctor_id,
                    doctor_name,
                    appointment_date,
                    appointment_time,
                    status
                )
                VALUES (?, ?, ?, ?, ?, 'Booked')
            """, (
                session["patient_id"],
                doctor["id"],
                doctor["name"],
                appointment_date,
                appointment_time
            ))

            conn.commit()
            conn.close()

            flash("Appointment booked successfully!")

            return redirect(url_for("my_appointments"))

        except sqlite3.IntegrityError:

            conn.rollback()
            conn.close()

            flash(
                "This time slot has already been booked. "
                "Please choose another."
            )

            return redirect(url_for("book_appointment"))

        except sqlite3.Error:

            conn.rollback()
            conn.close()

            app.logger.exception("Appointment booking failed")

            flash("Unable to book appointment. Please try again.")

            return redirect(url_for("book_appointment"))

    conn.close()

    return render_template(
        "appointment_booking.html",
        doctors=doctors,
        today=india_now().date().isoformat(),
        max_date=(
            india_now().date() + timedelta(days=90)
        ).isoformat()
    )


# --------------------------------------------------
# Get Available Appointment Slots - Patient Only
# --------------------------------------------------

@app.route("/api/appointment-slots")
@patient_required
def appointment_slots():

    doctor_id = request.args.get(
        "doctor_id", type=int
    )

    appointment_date = request.args.get(
        "appointment_date", ""
    ).strip()

    if not doctor_id or not appointment_date:

        return jsonify({
            "success": False,
            "message": "Please select a doctor and date.",
            "slots": []
        }), 400

    try:

        selected_date = datetime.strptime(
            appointment_date, "%Y-%m-%d"
        ).date()

    except ValueError:

        return jsonify({
            "success": False,
            "message": "Invalid appointment date.",
            "slots": []
        }), 400

    if (
        selected_date < india_now().date()
        or selected_date > india_now().date() + timedelta(days=90)
    ):

        return jsonify({
            "success": False,
            "message": "Please select a date within the next 90 days.",
            "slots": []
        }), 400

    conn = get_db_connection()

    doctor = conn.execute("""
        SELECT *
        FROM doctors
        WHERE id = ?
          AND status = 'Available'
    """, (doctor_id,)).fetchone()

    if not doctor:

        conn.close()

        return jsonify({
            "success": False,
            "message": "Doctor is not available.",
            "slots": []
        })

    slots = get_available_appointment_slots(
        doctor,
        selected_date,
        conn
    )

    allocation = get_op_allocation(
        doctor_id,
        selected_date,
        conn
    )

    quota_info = None

    if allocation:

        booked_count = get_online_booked_count(
            doctor_id,
            selected_date,
            conn
        )

        quota_info = {
            "total_slots": allocation["total_slots"],
            "offline_slots": allocation["offline_slots"],
            "online_slots": allocation["online_slots"],
            "online_booked": booked_count,
            "online_remaining": max(
                0,
                allocation["online_slots"] - booked_count
            ),
            "release_time": allocation["release_time"],
            "released": bool(allocation["released"])
        }

    conn.close()

    return jsonify({
        "success": True,
        "message": (
            "Available online appointment slots."
            if slots
            else "No online appointment slots available for this date."
        ),
        "slots": slots,
        "quota": quota_info
    })


# --------------------------------------------------
# My Appointments - Patient Only
# --------------------------------------------------

@app.route("/my-appointments")
@patient_required
def my_appointments():

    conn = get_db_connection()

    appointments = conn.execute("""
        SELECT *
        FROM appointments
        WHERE patient_id = ?
        ORDER BY appointment_date DESC, appointment_time ASC
    """, (session["patient_id"],)).fetchall()

    conn.close()

    return render_template(
        "my_appointments.html",
        appointments=appointments
    )


# --------------------------------------------------
# Cancel Appointment - Owner Only
# --------------------------------------------------

@app.route(
    "/cancel-appointment/<int:appointment_id>",
    methods=["POST"]
)
@patient_required
def cancel_appointment(appointment_id):

    conn = get_db_connection()

    cursor = conn.execute("""
        UPDATE appointments
        SET status = 'Cancelled'
        WHERE id = ?
          AND patient_id = ?
          AND status = 'Booked'
    """, (
        appointment_id,
        session["patient_id"]
    ))

    conn.commit()
    conn.close()

    if cursor.rowcount > 0:
        flash("Appointment cancelled successfully!")
    else:
        flash("Appointment not found or already cancelled.")

    return redirect(url_for("my_appointments"))


# --------------------------------------------------
# Medicine Scanner - Patient Only
# --------------------------------------------------

@app.route("/medicine-scanner")
@patient_required
def medicine_scanner():

    return render_template("medicine_scanner.html")


# --------------------------------------------------
# RxNorm Medicine Lookup - Patient Only
# --------------------------------------------------

@app.route("/api/medicine-lookup", methods=["POST"])
@patient_required
def medicine_lookup():

    data = request.get_json(silent=True) or {}

    search_term = str(
        data.get("search_term", "")
    ).strip()

    if not search_term:

        return jsonify({
            "success": False,
            "message": "Please provide a medicine name.",
            "results": []
        }), 400

    if len(search_term) > 100:

        return jsonify({
            "success": False,
            "message": "Search term is too long.",
            "results": []
        }), 400

    search_aliases = {
        "paracetamol": "acetaminophen",
        "calpol": "acetaminophen",
        "dolo": "acetaminophen",
        "dolo 650": "acetaminophen",
        "crocin": "acetaminophen"
    }

    normalized_term = search_term.lower().strip()

    terms_to_try = []

    mapped_term = search_aliases.get(normalized_term)

    if mapped_term:
        terms_to_try.append(mapped_term)

    terms_to_try.append(search_term)

    unique_terms = []

    for term in terms_to_try:

        if term.lower() not in [
            item.lower() for item in unique_terms
        ]:

            unique_terms.append(term)

    try:

        results = []
        matched_term = ""
        search_method = ""

        for term in unique_terms:

            results = rxnorm_exact_search(term)

            if results:
                matched_term = term
                search_method = "Exact"
                break

        if not results:

            for term in unique_terms:

                results = rxnorm_approximate_search(term)

                if results:
                    matched_term = term
                    search_method = "Approximate"
                    break

        return jsonify({
            "success": True,
            "source": "RxNorm - U.S. National Library of Medicine",
            "search_term": search_term,
            "matched_term": matched_term,
            "search_method": search_method,
            "match_found": len(results) > 0,
            "results": results,
            "message": (
                "Medicine database results found."
                if results
                else "No matching medicine found in RxNorm. "
                     "OCR information is available, but the medicine "
                     "is not verified by this database."
            )
        })

    except urllib.error.HTTPError as error:

        app.logger.warning(
            "RxNorm HTTP error: %s",
            error.code
        )

        return jsonify({
            "success": False,
            "error_code": "RXNORM_HTTP_ERROR",
            "message": (
                "RxNorm service returned an HTTP error. "
                "Please try again later."
            ),
            "results": []
        }), 502

    except (
        urllib.error.URLError,
        TimeoutError,
        ConnectionError
    ) as error:

        app.logger.warning(
            "RxNorm connection error: %s",
            error
        )

        return jsonify({
            "success": False,
            "error_code": "RXNORM_CONNECTION_ERROR",
            "message": (
                "Unable to connect to the medicine database. "
                "Please check your internet connection and try again."
            ),
            "results": []
        }), 502

    except json.JSONDecodeError as error:

        app.logger.warning(
            "RxNorm returned invalid JSON: %s",
            error
        )

        return jsonify({
            "success": False,
            "error_code": "RXNORM_INVALID_RESPONSE",
            "message": (
                "The medicine database returned an invalid response."
            ),
            "results": []
        }), 502

    except Exception:

        app.logger.exception(
            "Unexpected RxNorm lookup error"
        )

        return jsonify({
            "success": False,
            "error_code": "LOOKUP_FAILED",
            "message": (
                "Medicine database lookup failed. "
                "OCR information is still available."
            ),
            "results": []
        }), 500


# --------------------------------------------------
# QR Scanner - Public
# --------------------------------------------------

@app.route("/qr-scanner")
def qr_scanner():

    return render_template("qr_scanner.html")


@app.route("/validate-hospital-qr", methods=["POST"])
def validate_hospital_qr():

    data = request.get_json(silent=True) or {}

    scanned_code = str(
        data.get("qr_code", "")
    ).strip()

    if not scanned_code:

        return jsonify({
            "success": False,
            "message": "No QR code detected."
        }), 400

    if secrets.compare_digest(
        scanned_code,
        SMARTCARE_QR_TOKEN
    ):

        return jsonify({
            "success": True,
            "message": "Valid SmartCare Hospital QR Code!",
            "redirect_url": url_for("home")
        })

    return jsonify({
        "success": False,
        "message": "Invalid QR Code."
    }), 400
# --------------------------------------------------
# Medicine Timings
# --------------------------------------------------

MEDICINE_TIMINGS = {
    "Before Breakfast": "time_before_breakfast",
    "After Breakfast": "time_after_breakfast",
    "Before Lunch": "time_before_lunch",
    "After Lunch": "time_after_lunch",
    "Before Dinner": "time_before_dinner",
    "After Dinner": "time_after_dinner"
}


# --------------------------------------------------
# Medicine Reminder Page - Patient Only
# --------------------------------------------------

@app.route("/medicine-reminder")
@patient_required
def medicine_reminder():

    conn = get_db_connection()

    reminders = conn.execute("""
        SELECT *
        FROM medicine_reminders
        WHERE patient_id = ?
        ORDER BY reminder_time ASC
    """, (session["patient_id"],)).fetchall()

    conn.close()

    return render_template(
        "medicine_reminder.html",
        reminders=reminders
    )


# --------------------------------------------------
# Save Medicine Reminders - Patient Only
# --------------------------------------------------

@app.route("/save-reminder", methods=["POST"])
@patient_required
def save_reminder():

    medicine_name = request.form.get(
        "medicine_name", ""
    ).strip()

    dosage = request.form.get(
        "dosage", ""
    ).strip()

    selected_periods = request.form.getlist("periods")

    if not medicine_name:
        flash("Please enter medicine name.")
        return redirect(url_for("medicine_reminder"))

    if len(medicine_name) > 100 or len(dosage) > 100:
        flash("Medicine name or dosage is too long.")
        return redirect(url_for("medicine_reminder"))

    if not selected_periods:
        flash("Please select at least one medicine timing.")
        return redirect(url_for("medicine_reminder"))

    if (
        len(selected_periods) != len(set(selected_periods))
        or any(
            period not in MEDICINE_TIMINGS
            for period in selected_periods
        )
    ):
        flash("Please select valid medicine timings.")
        return redirect(url_for("medicine_reminder"))

    validated_reminders = []

    for period in selected_periods:

        time_field = MEDICINE_TIMINGS[period]

        reminder_time = request.form.get(
            time_field, ""
        ).strip()

        try:
            datetime.strptime(reminder_time, "%H:%M")
        except ValueError:
            flash("Please select a valid time for " + period + ".")
            return redirect(url_for("medicine_reminder"))

        validated_reminders.append(
            (period, reminder_time)
        )

    patient_id = session["patient_id"]

    conn = get_db_connection()

    try:

        for period, reminder_time in validated_reminders:

            existing = conn.execute("""
                SELECT id
                FROM medicine_reminders
                WHERE patient_id = ?
                  AND LOWER(TRIM(medicine_name)) = LOWER(TRIM(?))
                  AND LOWER(TRIM(COALESCE(dosage, ''))) = LOWER(TRIM(?))
                  AND period = ?
            """, (
                patient_id,
                medicine_name,
                dosage,
                period
            )).fetchone()

            if existing:

                conn.execute("""
                    UPDATE medicine_reminders
                    SET reminder_time = ?
                    WHERE id = ?
                      AND patient_id = ?
                """, (
                    reminder_time,
                    existing["id"],
                    patient_id
                ))

            else:

                conn.execute("""
                    INSERT INTO medicine_reminders
                    (
                        medicine_name,
                        dosage,
                        period,
                        reminder_time,
                        patient_id
                    )
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    medicine_name,
                    dosage,
                    period,
                    reminder_time,
                    patient_id
                ))

        conn.commit()

        flash("Medicine reminders saved successfully!")

    except sqlite3.Error:

        conn.rollback()

        flash("Unable to save reminders. Please try again.")

    finally:
        conn.close()

    return redirect(url_for("medicine_reminder"))


# --------------------------------------------------
# Delete Individual Reminder - Owner Only
# --------------------------------------------------

@app.route(
    "/delete-reminder/<int:reminder_id>",
    methods=["POST"]
)
@patient_required
def delete_reminder(reminder_id):

    conn = get_db_connection()

    cursor = conn.execute("""
        DELETE FROM medicine_reminders
        WHERE id = ?
          AND patient_id = ?
    """, (
        reminder_id,
        session["patient_id"]
    ))

    conn.commit()

    if cursor.rowcount > 0:
        flash("Medicine reminder deleted successfully!")
    else:
        flash("Medicine reminder not found.")

    conn.close()

    return redirect(url_for("medicine_reminder"))


# --------------------------------------------------
# Save Scanned Medicine - Patient Only
# Supports JSON and multipart image uploads
# --------------------------------------------------

@app.route("/save-medicine", methods=["POST"])
@patient_required
def save_medicine():

    # Support existing JSON scanner and new photo scanner.
    if request.is_json:

        data = request.get_json(silent=True) or {}

        front_upload = None
        back_upload = None

    else:

        data = request.form

        front_upload = request.files.get("front_image")
        back_upload = request.files.get("back_image")

    medicine_name = str(
        data.get("medicine_name", "")
    ).strip()

    generic_name = str(
        data.get("generic_name", "")
    ).strip()

    strength = str(
        data.get("strength", "")
    ).strip()

    manufacturer = str(
        data.get("manufacturer", "")
    ).strip()

    uses = str(
        data.get("uses", "")
    ).strip()

    expiry_date = str(
        data.get("expiry_date", "Not identified")
    ).strip()

    expiry_status = str(
        data.get("expiry_status", "Not identified")
    ).strip()

    scanned_text = str(
        data.get("scanned_text", "")
    ).strip()

    if (
        not medicine_name
        or medicine_name == "Not identified"
        or not scanned_text
    ):

        return jsonify({
            "success": False,
            "message": (
                "Medicine name and readable scan text are required."
            )
        }), 400

    if len(scanned_text) > 10000:
        return jsonify({
            "success": False,
            "message": "Scanned text is too long."
        }), 400

    if (
        len(medicine_name) > 150
        or len(generic_name) > 200
        or len(strength) > 100
        or len(manufacturer) > 150
        or len(uses) > 1000
    ):

        return jsonify({
            "success": False,
            "message": "One or more medicine details are too long."
        }), 400

    if len(expiry_date) > 20:
        return jsonify({
            "success": False,
            "message": "Invalid expiry date information."
        }), 400

    allowed_expiry_statuses = [
        "Expired",
        "Not expired",
        "Not identified"
    ]

    if expiry_status not in allowed_expiry_statuses:
        expiry_status = "Not identified"

    patient_id = session["patient_id"]

    front_filename = None
    back_filename = None

    conn = get_db_connection()

    try:

        # Save images privately, never in the public static folder.
        if front_upload and front_upload.filename:

            front_filename = save_private_medicine_image(
                front_upload
            )

        if back_upload and back_upload.filename:

            back_filename = save_private_medicine_image(
                back_upload
            )

        previous_records = conn.execute("""
            SELECT *
            FROM medicine_history
            WHERE patient_id = ?
              AND LOWER(TRIM(medicine_name)) = LOWER(TRIM(?))
              AND LOWER(TRIM(COALESCE(strength, ''))) = LOWER(TRIM(?))
            ORDER BY id DESC
            LIMIT 5
        """, (
            patient_id,
            medicine_name,
            strength
        )).fetchall()

        previous_scans = [
            {
                "id": record["id"],
                "medicine_name": record["medicine_name"],
                "generic_name": record["generic_name"],
                "strength": record["strength"],
                "front_image_available": bool(
                    record["front_image"]
                ),
                "back_image_available": bool(
                    record["back_image"]
                )
            }
            for record in previous_records
        ]

        conn.execute("""
            INSERT INTO medicine_history
            (
                medicine_name,
                generic_name,
                strength,
                manufacturer,
                scanned_text,
                patient_id,
                expiry_date,
                expiry_status,
                uses,
                front_image,
                back_image
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            medicine_name,
            generic_name,
            strength,
            manufacturer,
            scanned_text,
            patient_id,
            expiry_date,
            expiry_status,
            uses,
            front_filename,
            back_filename
        ))

        conn.commit()

    except ValueError as error:

        conn.rollback()

        delete_private_medicine_image(front_filename)
        delete_private_medicine_image(back_filename)

        return jsonify({
            "success": False,
            "message": str(error)
        }), 400

    except sqlite3.Error:

        conn.rollback()

        delete_private_medicine_image(front_filename)
        delete_private_medicine_image(back_filename)

        app.logger.exception(
            "Medicine history save failed"
        )

        return jsonify({
            "success": False,
            "message": "Unable to save medicine history."
        }), 500

    except Exception:

        conn.rollback()

        delete_private_medicine_image(front_filename)
        delete_private_medicine_image(back_filename)

        app.logger.exception(
            "Unexpected medicine save error"
        )

        return jsonify({
            "success": False,
            "message": "Unable to process medicine images."
        }), 500

    finally:
        conn.close()

    return jsonify({
        "success": True,
        "message": "Medicine saved successfully!",
        "expiry_date": expiry_date,
        "expiry_status": expiry_status,
        "uses": uses,
        "front_image_saved": bool(front_filename),
        "back_image_saved": bool(back_filename),
        "previous_scan_found": len(previous_scans) > 0,
        "previous_scans": previous_scans
    })


# --------------------------------------------------
# Private Medicine Image Access - Owner Only
# --------------------------------------------------

@app.route(
    "/medicine-image/<int:medicine_id>/<string:side>"
)
@patient_required
def medicine_image(medicine_id, side):

    if side not in ["front", "back"]:
        abort(404)

    image_column = (
        "front_image"
        if side == "front"
        else "back_image"
    )

    conn = get_db_connection()

    record = conn.execute(
        f"""
        SELECT {image_column}
        FROM medicine_history
        WHERE id = ?
          AND patient_id = ?
        """,
        (
            medicine_id,
            session["patient_id"]
        )
    ).fetchone()

    conn.close()

    if not record or not record[image_column]:
        abort(404)

    filename = record[image_column]

    if not re.fullmatch(
        r"[a-f0-9-]{36}\.(jpg|png|webp)",
        filename,
        re.IGNORECASE
    ):
        abort(404)

    image_path = MEDICINE_UPLOAD_FOLDER / filename

    if not image_path.is_file():
        abort(404)

    return send_file(
        image_path,
        conditional=True,
        max_age=0
    )


# --------------------------------------------------
# Medicine History - Patient Only
# --------------------------------------------------

@app.route("/medicine-history")
@patient_required
def medicine_history():

    conn = get_db_connection()

    records = conn.execute("""
        SELECT *
        FROM medicine_history
        WHERE patient_id = ?
        ORDER BY id DESC
    """, (session["patient_id"],)).fetchall()

    conn.close()

    return render_template(
        "medicine_history.html",
        medicines=records
    )


# --------------------------------------------------
# Delete Medicine History - Owner Only
# --------------------------------------------------

@app.route(
    "/delete-medicine/<int:medicine_id>",
    methods=["POST"]
)
@patient_required
def delete_medicine(medicine_id):

    conn = get_db_connection()

    record = conn.execute("""
        SELECT front_image, back_image
        FROM medicine_history
        WHERE id = ?
          AND patient_id = ?
    """, (
        medicine_id,
        session["patient_id"]
    )).fetchone()

    if not record:

        conn.close()

        flash("Medicine record not found.")

        return redirect(url_for("medicine_history"))

    try:

        conn.execute("""
            DELETE FROM medicine_history
            WHERE id = ?
              AND patient_id = ?
        """, (
            medicine_id,
            session["patient_id"]
        ))

        conn.commit()

    except sqlite3.Error:

        conn.rollback()
        conn.close()

        app.logger.exception(
            "Medicine history deletion failed"
        )

        flash("Unable to delete medicine record.")

        return redirect(url_for("medicine_history"))

    conn.close()

    delete_private_medicine_image(record["front_image"])
    delete_private_medicine_image(record["back_image"])

    flash("Medicine history deleted successfully!")

    return redirect(url_for("medicine_history"))


# --------------------------------------------------
# Staff Login
# --------------------------------------------------

@app.route("/staff-login", methods=["GET", "POST"])
def staff_login():

    if request.method == "POST":

        username = request.form.get(
            "username", ""
        ).strip()

        password = request.form.get(
            "password", ""
        )

        conn = get_db_connection()

        staff = conn.execute(
            "SELECT * FROM staff WHERE username = ?",
            (username,)
        ).fetchone()

        conn.close()

        if staff and check_password_hash(
            staff["password"], password
        ):

            session.clear()
            session["staff"] = username

            return redirect(url_for("home"))

        flash("Invalid username or password")

    return render_template("staff_login.html")


# --------------------------------------------------
# Staff Dashboard
# --------------------------------------------------

@app.route("/staff-dashboard")
@staff_required
def staff_dashboard():

    conn = get_db_connection()

    records = conn.execute("""
        SELECT *
        FROM op_status
        ORDER BY id ASC
    """).fetchall()

    bed_records = conn.execute("""
        SELECT *
        FROM bed_availability
    """).fetchall()

    doctor_records = conn.execute("""
        SELECT *
        FROM doctors
        ORDER BY id ASC
    """).fetchall()

    today_allocations = conn.execute("""
        SELECT *
        FROM op_slot_allocations
        WHERE allocation_date <= ?
    """, (
        india_now().date().isoformat(),
    )).fetchall()

    for allocation in today_allocations:

        refresh_op_slot_release(
            allocation,
            conn
        )

    allocations = conn.execute("""
        SELECT a.*,
               d.specialization,
               d.time AS doctor_time
        FROM op_slot_allocations a
        LEFT JOIN doctors d ON d.id = a.doctor_id
        ORDER BY a.allocation_date DESC, a.doctor_name ASC
    """).fetchall()

    allocation_rows = []

    for allocation in allocations:

        booked_count = get_online_booked_count(
            allocation["doctor_id"],
            date.fromisoformat(
                allocation["allocation_date"]
            ),
            conn
        )

        row = dict(allocation)

        row["online_booked"] = booked_count

        row["online_remaining"] = max(
            0,
            allocation["online_slots"] - booked_count
        )

        row["offline_after_release"] = (
            allocation["offline_slots"]
            + (
                allocation["online_slots"] - booked_count
                if allocation["released"]
                else 0
            )
        )

        allocation_rows.append(row)

    conn.close()

    return render_template(
        "staff_dashboard.html",
        op_status=records,
        beds=bed_records,
        doctors=doctor_records,
        op_allocations=allocation_rows,
        today=india_now().date().isoformat()
    )

# --------------------------------------------------
# Staff Logout
# --------------------------------------------------

@app.route("/logout")
def logout():

    session.clear()

    return redirect(url_for("home"))

# --------------------------------------------------
# Update OP Details - Staff Only
# --------------------------------------------------


@app.route("/update-op", methods=["POST"])
@staff_required
def update_op():

    doctor_name = request.form.get(
        "doctor_name", ""
    ).strip()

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

    try:
        doctor = conn.execute("""
            SELECT id
            FROM op_status
            WHERE doctor_name = ?
        """, (doctor_name,)).fetchone()

        if not doctor:
            flash("Doctor not found.")
            return redirect(url_for("staff_dashboard"))

        conn.execute("""
            UPDATE op_status
            SET status = ?,
                waiting = ?,
                remaining = ?
            WHERE doctor_name = ?
        """, (
            status,
            waiting,
            remaining,
            doctor_name
        ))

        # Create notifications for registered patients
        patients = conn.execute("""
            SELECT id FROM patients
        """).fetchall()

        current_time = datetime.now(
            ZoneInfo("Asia/Kolkata")
        ).strftime("%Y-%m-%d %H:%M:%S")

        title = "OP Status Updated"

        message = (
            f"{doctor_name}: {status}. "
            f"Patients waiting: {waiting}. "
            f"Remaining slots: {remaining}."
        )

        for patient in patients:
            conn.execute("""
                INSERT INTO notifications (
                    patient_id,
                    title,
                    message,
                    notification_type,
                    is_read,
                    created_at
                )
                VALUES (?, ?, ?, 'OP', 0, ?)
            """, (
                patient["id"],
                title,
                message,
                current_time
            ))

        conn.commit()

        flash(
            "OP details updated and patient notifications created!"
        )

    except Exception:
        conn.rollback()
        app.logger.exception("OP notification update failed")
        flash("Unable to update OP details. Please try again.")

    finally:
        conn.close()

    return redirect(url_for("staff_dashboard"))


@app.route("/notifications")
@patient_required
def notifications():

    conn = get_db_connection()

    items = conn.execute("""
        SELECT id, title, message,
               notification_type, is_read, created_at
        FROM notifications
        WHERE patient_id = ?
        ORDER BY id DESC
    """, (session["patient_id"],)).fetchall()

    conn.close()

    return render_template(
        "notifications.html",
        notifications=items
    )


@app.route("/notifications/read", methods=["POST"])
@patient_required
def mark_notifications_read():

    conn = get_db_connection()

    conn.execute("""
        UPDATE notifications
        SET is_read = 1
        WHERE patient_id = ?
    """, (session["patient_id"],))

    conn.commit()
    conn.close()

    flash("All notifications marked as read.")

    return redirect(url_for("notifications"))
 
# --------------------------------------------------
# Update Bed Availability - Staff Only
# --------------------------------------------------

@app.route("/update-beds", methods=["POST"])
@staff_required
def update_beds():

    bed_type = request.form.get("bed_type")

    try:

        available_beds = int(
            request.form.get("available_beds")
        )

    except (ValueError, TypeError):

        flash("Please enter a valid bed count.")

        return redirect(url_for("staff_dashboard"))

    conn = get_db_connection()

    bed = conn.execute("""
        SELECT total_beds
        FROM bed_availability
        WHERE bed_type = ?
    """, (bed_type,)).fetchone()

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

        conn.execute("""
            UPDATE bed_availability
            SET available_beds = ?
            WHERE bed_type = ?
        """, (
            available_beds,
            bed_type
        ))

        conn.commit()

        flash("Bed availability updated successfully!")

    conn.close()

    return redirect(url_for("staff_dashboard"))


# --------------------------------------------------
# Initialize Database on Application Startup
# --------------------------------------------------

create_database()

create_medicine_reminders_table()

initialize_patient_privacy()

initialize_doctor_management()

initialize_appointments()

initialize_op_slot_allocations()


# --------------------------------------------------
# Start OP Automatic Release Scheduler
# --------------------------------------------------

start_op_scheduler()

atexit.register(
    lambda: op_scheduler.shutdown(wait=False)
    if op_scheduler.running else None
)


# --------------------------------------------------
# Run Application
# --------------------------------------------------

if __name__ == "__main__":

    app.run(
        host="0.0.0.0",
        port=5000,
        debug=False
    )