
import sqlite3
from werkzeug.security import generate_password_hash


def create_database():

    conn = sqlite3.connect("smartcare.db")
    cursor = conn.cursor()

    # 1. OP Status Table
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

    # 2. Bed Availability Table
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

    # 3. Staff Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS staff (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE,
            password TEXT
        )
    """)

    cursor.execute(
        "SELECT id FROM staff WHERE username = ?",
        ("staff",)
    )

    if cursor.fetchone() is None:
        cursor.execute("""
            INSERT INTO staff (username, password)
            VALUES (?, ?)
        """, (
            "staff",
            generate_password_hash("SmartCare@123")
        ))

    # 4. Medicine History Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS medicine_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            medicine_name TEXT,
            generic_name TEXT,
            strength TEXT,
            manufacturer TEXT,
            scanned_text TEXT,
            scan_date TEXT
        )
    """)

    # 5. Appointments Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS appointments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER,
            doctor_id INTEGER,
            doctor_name TEXT,
            appointment_date TEXT,
            appointment_time TEXT,
            status TEXT DEFAULT 'Booked',
            created_at TEXT
        )
    """)

    cursor.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS
        unique_active_doctor_appointment
        ON appointments (
            doctor_id,
            appointment_date,
            appointment_time
        )
        WHERE status = 'Booked'
    """)

    # 6. OP Slot Allocation Table
    cursor.execute("""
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

    # 7. Patient Notifications Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            notification_type TEXT DEFAULT 'OP',
            is_read INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        )
    """)

    cursor.execute("""
        CREATE INDEX IF NOT EXISTS
        idx_notifications_patient
        ON notifications (patient_id, is_read)
    """)

    conn.commit()
    conn.close()

    print("SmartCare Database Updated Successfully!")


if __name__ == "__main__":
    create_database()
