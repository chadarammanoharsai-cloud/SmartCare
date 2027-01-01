
import sqlite3
from werkzeug.security import generate_password_hash


def create_database():

    conn = sqlite3.connect("smartcare.db")
    cursor = conn.cursor()

    # OP Status Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS op_status (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doctor_name TEXT UNIQUE,
            status TEXT,
            waiting INTEGER,
            remaining INTEGER
        )
    """)

    doctors = [
        ("Dr. Ravi Kumar", "OP Running", 15, 10),
        ("Dr. Priya Sharma", "OP Running", 8, 12),
        ("Dr. Arun", "OP Completed", 0, 0)
    ]

    for doctor in doctors:
        cursor.execute("""
            INSERT OR IGNORE INTO op_status
            (doctor_name, status, waiting, remaining)
            VALUES (?, ?, ?, ?)
        """, doctor)

    # Bed Availability Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS bed_availability (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bed_type TEXT UNIQUE,
            total_beds INTEGER,
            available_beds INTEGER
        )
    """)

    beds = [
        ("ICU", 10, 5),
        ("General Ward", 50, 20)
    ]

    for bed in beds:
        cursor.execute("""
            INSERT OR IGNORE INTO bed_availability
            (bed_type, total_beds, available_beds)
            VALUES (?, ?, ?)
        """, bed)

    # Staff Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS staff (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE,
            password TEXT
        )
    """)

    username = "staff"
    password = generate_password_hash("SmartCare@123")

    cursor.execute("""
        INSERT OR IGNORE INTO staff (username, password)
        VALUES (?, ?)
    """, (username, password))

    # Medicine History Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS medicine_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            medicine_name TEXT NOT NULL,
            generic_name TEXT,
            strength TEXT,
            manufacturer TEXT,
            scanned_text TEXT,
            scan_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Doctor Appointments Table
    cursor.execute("""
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

    # Prevent two active appointments for the same doctor and time
    cursor.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS unique_active_doctor_slot
        ON appointments (
            doctor_id,
            appointment_date,
            appointment_time
        )
        WHERE status = 'Booked'
    """)

    conn.commit()
    conn.close()

    print("SmartCare Database Updated Successfully!")


if __name__ == "__main__":
    create_database()
