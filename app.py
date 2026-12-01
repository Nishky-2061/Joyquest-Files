"""JoyQuest Sports Community: Flask application backed by the existing MySQL database."""

from contextlib import closing
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
import hmac
import logging
import secrets
import threading

import mysql.connector
from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from config import Config


app = Flask(__name__)
app.config.from_object(Config)
if not app.config.get("SECRET_KEY"):
    # Keeps local development usable; set FLASK_SECRET_KEY in .env for sessions
    # that should survive a restart.
    app.config["SECRET_KEY"] = secrets.token_hex(32)
    app.logger.warning("FLASK_SECRET_KEY is unset; using an ephemeral development key.")

app.logger.setLevel(logging.INFO)

REQUIRED_TABLES = {
    "towers",
    "flats",
    "residents",
    "sports",
    "sports_interest",
    "facilities",
    "matches",
    "match_responses",
    "bookings",
    "feedback",
}
SUPPORT_COLUMNS = {
    "user_accounts": {"resident_id", "password_hash", "is_active", "created_at"},
    "notifications": {
        "notification_id", "resident_id", "match_id", "title", "message",
        "is_read", "created_at",
    },
}
_schema_ready = False
_schema_lock = threading.Lock()


class DatabaseUnavailable(Exception):
    """A safe-to-display database connection or schema error."""


def _initialize_support_schema(connection):
    """Inspect the existing database, then create only missing Phase 3 tables."""
    configured_database = str(app.config.get("MYSQL_DATABASE", "")).lower()
    if configured_database != "joyquest":
        raise DatabaseUnavailable("Configure MYSQL_DATABASE=joyquest before running JoyQuest.")

    cursor = connection.cursor()
    try:
        cursor.execute("SELECT DATABASE()")
        active_database = cursor.fetchone()[0]
        if not active_database or active_database.lower() != "joyquest":
            raise DatabaseUnavailable("The selected MySQL database is not joyquest.")

        cursor.execute(
            """SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES
               WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE'""",
            (active_database,),
        )
        found_tables = {row[0].lower() for row in cursor.fetchall()}
        missing_tables = sorted(REQUIRED_TABLES - found_tables)
        if missing_tables:
            raise DatabaseUnavailable(
                "The existing joyquest schema is incomplete; missing: "
                + ", ".join(missing_tables)
            )

        cursor.execute(
            """CREATE TABLE IF NOT EXISTS User_Accounts (
                   Resident_ID VARCHAR(10) PRIMARY KEY,
                   Password_Hash VARCHAR(255) NOT NULL,
                   Is_Active BOOLEAN NOT NULL DEFAULT TRUE,
                   Created_At TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                   FOREIGN KEY (Resident_ID) REFERENCES Residents(Resident_ID)
               ) ENGINE=InnoDB"""
        )
        cursor.execute(
            """CREATE TABLE IF NOT EXISTS Notifications (
                   Notification_ID VARCHAR(15) PRIMARY KEY,
                   Resident_ID VARCHAR(10) NOT NULL,
                   Match_ID VARCHAR(10) NOT NULL,
                   Title VARCHAR(150) NOT NULL,
                   Message VARCHAR(500) NOT NULL,
                   Is_Read BOOLEAN NOT NULL DEFAULT FALSE,
                   Created_At TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                   INDEX idx_notifications_resident_created (Resident_ID, Created_At),
                   CONSTRAINT fk_joyquest_notification_resident
                       FOREIGN KEY (Resident_ID) REFERENCES Residents(Resident_ID),
                   CONSTRAINT fk_joyquest_notification_match
                       FOREIGN KEY (Match_ID) REFERENCES Matches(Match_ID)
               ) ENGINE=InnoDB"""
        )

        cursor.execute(
            """SELECT TABLE_NAME, COLUMN_NAME
               FROM INFORMATION_SCHEMA.COLUMNS
               WHERE TABLE_SCHEMA = %s AND TABLE_NAME IN ('User_Accounts', 'Notifications')""",
            (active_database,),
        )
        columns_by_table = {}
        for table_name, column_name in cursor.fetchall():
            columns_by_table.setdefault(table_name.lower(), set()).add(column_name.lower())
        for table_name, expected in SUPPORT_COLUMNS.items():
            missing = expected - columns_by_table.get(table_name, set())
            if missing:
                raise DatabaseUnavailable(
                    f"The existing {table_name} support table is missing required columns."
                )
    finally:
        cursor.close()


def get_db_connection():
    """Open a MySQL connection and verify the original schema before setup."""
    global _schema_ready
    connection = None
    try:
        connection = mysql.connector.connect(
            host=app.config["MYSQL_HOST"],
            port=app.config["MYSQL_PORT"],
            user=app.config["MYSQL_USER"],
            password=app.config["MYSQL_PASSWORD"],
            database=app.config["MYSQL_DATABASE"],
            connection_timeout=5,
            autocommit=False,
        )
        if not _schema_ready:
            with _schema_lock:
                if not _schema_ready:
                    _initialize_support_schema(connection)
                    _schema_ready = True
        return connection
    except DatabaseUnavailable:
        if connection is not None:
            try:
                connection.close()
            except mysql.connector.Error:
                pass
        raise
    except mysql.connector.Error as exc:
        if connection is not None:
            try:
                connection.close()
            except mysql.connector.Error:
                pass
        app.logger.error(
            "MySQL connection or schema setup failed (%s, error %s).",
            type(exc).__name__, getattr(exc, "errno", "unknown"),
        )
        raise DatabaseUnavailable("JoyQuest could not connect to the configured MySQL database.") from exc


def db_connection():
    """Return this request's connection, opening one on first use."""
    connection = getattr(g, "db_connection", None)
    if connection is None:
        connection = get_db_connection()
        g.db_connection = connection
    return connection


@app.teardown_appcontext
def close_db_connection(_error=None):
    connection = g.pop("db_connection", None)
    if connection is not None:
        try:
            connection.close()
        except mysql.connector.Error:
            app.logger.warning("Could not close a MySQL connection cleanly.")


def make_id(prefix, hex_length):
    """Return a short random identifier that fits the legacy VARCHAR columns."""
    return prefix + secrets.token_hex((hex_length + 1) // 2)[:hex_length]


@app.template_filter("clock")
def format_clock(value):
    if value is None:
        return "—"
    return mysql_time_as_time(value).strftime("%I:%M %p").lstrip("0")


@app.template_filter("long_date")
def format_long_date(value):
    if value is None:
        return "—"
    if isinstance(value, str):
        value = date.fromisoformat(value)
    return value.strftime("%d %b %Y")


@app.template_filter("inr")
def format_inr(value):
    return f"₹{Decimal(str(value or 0)):,.2f}"


@app.template_filter("status_class")
def format_status_class(value):
    return str(value or "unknown").strip().lower().replace(" ", "-")


def mysql_time_as_time(value):
    """mysql-connector can expose TIME columns as time or timedelta values."""
    if isinstance(value, time):
        return value
    if isinstance(value, timedelta):
        seconds = int(value.total_seconds()) % (24 * 60 * 60)
        return time(seconds // 3600, (seconds % 3600) // 60, seconds % 60)
    return datetime.strptime(str(value)[:8], "%H:%M:%S").time()


def decimal_hours(value):
    return Decimal(str(value))


def facility_availability_details(
    connection, facility, booking_date, start_time, duration, *, lock=False
):
    """Return availability and the first conflict using JoyQuest's overlap rule."""
    cursor = connection.cursor(dictionary=True)
    try:
        lock_suffix = " FOR UPDATE" if lock else ""
        cursor.execute(
            "SELECT Facility_ID FROM Facilities WHERE Facility_Name = %s" + lock_suffix,
            (facility,),
        )
        if not cursor.fetchone():
            return {"available": False, "conflict_start": None, "conflict_end": None}
        earliest = booking_date - timedelta(days=1)
        latest = booking_date + timedelta(days=1)
        cursor.execute(
            """SELECT Booking_Date, Start_Time, Duration_Hours, Booking_Status
               FROM Bookings
               WHERE Facility = %s AND Booking_Date BETWEEN %s AND %s
               ORDER BY Booking_Date, Start_Time""" + lock_suffix,
            (facility, earliest, latest),
        )
        requested_start = datetime.combine(booking_date, start_time)
        requested_end = requested_start + timedelta(minutes=int(duration * Decimal(60)))
        for row in cursor.fetchall():
            status = (row["Booking_Status"] or "").strip().lower()
            if status in {"cancelled", "canceled", "rejected", "completed"}:
                continue
            existing_start = datetime.combine(
                row["Booking_Date"], mysql_time_as_time(row["Start_Time"])
            )
            existing_end = existing_start + timedelta(
                minutes=int(decimal_hours(row["Duration_Hours"]) * Decimal(60))
            )
            if requested_start < existing_end and existing_start < requested_end:
                return {
                    "available": False,
                    "conflict_start": existing_start,
                    "conflict_end": existing_end,
                }

        # Some older matches may not have a corresponding Bookings row. Count
        # those committed time slots as well so they cannot be double-booked.
        cursor.execute(
            """SELECT m.Match_Date, m.Start_Time, m.Duration_Hours
               FROM Matches AS m
               WHERE m.Facility = %s AND m.Match_Date BETWEEN %s AND %s
                 AND LOWER(COALESCE(m.Match_Status, '')) NOT IN
                     ('cancelled', 'canceled', 'completed')
                 AND NOT EXISTS (
                     SELECT 1 FROM Bookings AS b
                     WHERE b.Match_ID = m.Match_ID
                 )
               ORDER BY m.Match_Date, m.Start_Time""" + lock_suffix,
            (facility, earliest, latest),
        )
        for row in cursor.fetchall():
            existing_start = datetime.combine(
                row["Match_Date"], mysql_time_as_time(row["Start_Time"])
            )
            existing_end = existing_start + timedelta(
                minutes=int(decimal_hours(row["Duration_Hours"]) * Decimal(60))
            )
            if requested_start < existing_end and existing_start < requested_end:
                return {
                    "available": False,
                    "conflict_start": existing_start,
                    "conflict_end": existing_end,
                }
        return {"available": True, "conflict_start": None, "conflict_end": None}
    finally:
        cursor.close()


def facility_is_available(connection, facility, booking_date, start_time, duration):
    """Lock and recheck a facility inside the caller's booking transaction."""
    return facility_availability_details(
        connection, facility, booking_date, start_time, duration, lock=True
    )["available"]


def current_resident(connection=None):
    resident_id = session.get("resident_id")
    if not resident_id:
        return None
    connection = connection or db_connection()
    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute(
            """SELECT Resident_ID, Society, Tower_ID, Flat_ID, Flat_No,
                      Resident_Name, Age, Gender, Registration_Date
               FROM Residents WHERE Resident_ID = %s""",
            (resident_id,),
        )
        return cursor.fetchone()
    finally:
        cursor.close()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("resident_id"):
            flash("Please log in to continue.", "info")
            return redirect(url_for("login"))
        resident = current_resident()
        if not resident:
            session.clear()
            flash("Your resident profile could not be found. Please log in again.", "error")
            return redirect(url_for("login"))
        session["resident_name"] = resident["Resident_Name"]
        g.current_resident = resident
        return view(*args, **kwargs)

    return wrapped


@app.before_request
def protect_post_requests():
    if request.method == "POST":
        expected = session.get("csrf_token", "")
        supplied = request.form.get("csrf_token", "") or request.headers.get("X-CSRF-Token", "")
        if not expected or not supplied or not hmac.compare_digest(expected, supplied):
            abort(400)


@app.context_processor
def inject_template_values():
    if not session.get("csrf_token"):
        session["csrf_token"] = secrets.token_urlsafe(32)
    return {
        "csrf_token": session["csrf_token"],
        "nav_resident_name": session.get("resident_name"),
        "nav_resident_id": session.get("resident_id"),
    }


@app.errorhandler(DatabaseUnavailable)
def handle_database_unavailable(error):
    app.logger.info("Database request unavailable: %s", error)
    return render_template("error.html", title="Database unavailable"), 503


@app.errorhandler(mysql.connector.Error)
def handle_mysql_error(error):
    app.logger.error("A database operation failed (%s).", type(error).__name__)
    return render_template("error.html", title="Database request failed"), 503


@app.errorhandler(400)
def handle_bad_request(_error):
    return render_template("error.html", title="Request could not be verified"), 400


@app.errorhandler(404)
def handle_not_found(_error):
    return render_template("error.html", title="Page not found"), 404


@app.errorhandler(403)
def handle_forbidden(_error):
    return render_template("error.html", title="You do not have access to that page"), 403


@app.errorhandler(500)
def handle_server_error(error):
    app.logger.error("Unhandled request error (%s).", type(error).__name__)
    return render_template("error.html", title="Something went wrong"), 500


ANALYTICS_PRIVACY_THRESHOLD = 5


def _analytics_buckets(cursor, query, params=(), *, suppress_small=False):
    """Read aggregate label/value rows and suppress small resident cohorts."""
    cursor.execute(query, params)
    buckets = []
    suppressed_total = 0
    suppressed = False
    for row in cursor.fetchall():
        label = str(row["Label"] or "Not recorded").strip() or "Not recorded"
        value = int(row["Value"] or 0)
        if suppress_small and 0 < value < ANALYTICS_PRIVACY_THRESHOLD:
            suppressed = True
            suppressed_total += value
            continue
        buckets.append({"label": label, "value": value})
    if suppress_small and suppressed_total >= ANALYTICS_PRIVACY_THRESHOLD:
        buckets.append({"label": "Small groups hidden", "value": suppressed_total})
    return {"items": buckets, "suppressed": suppressed}


def _upcoming_analytics_matches(cursor, sport=None):
    """Return a few real future matches with open YES spots, without resident details."""
    clauses = [
        "(m.Match_Date > CURDATE() OR (m.Match_Date = CURDATE() AND m.Start_Time > CURTIME()))",
        "LOWER(TRIM(COALESCE(m.Match_Status, ''))) NOT IN ('cancelled', 'canceled', 'completed', 'full')",
        "m.Players_Required IS NOT NULL",
        "COALESCE(player_counts.Players_Joined, 0) < m.Players_Required",
    ]
    params = []
    if sport:
        clauses.append("m.Sport = %s")
        params.append(sport)
    cursor.execute(
        """SELECT m.Match_ID, m.Sport, m.Match_Date, m.Start_Time,
                  m.Duration_Hours, m.Players_Required, m.Facility,
                  t.Tower_Name,
                  COALESCE(player_counts.Players_Joined, 0) AS Players_Joined,
                  m.Players_Required - COALESCE(player_counts.Players_Joined, 0) AS Spots_Left
           FROM Matches AS m
           LEFT JOIN Towers AS t ON t.Tower_ID = m.Tower_ID
           LEFT JOIN (
               SELECT Match_ID,
                      COUNT(DISTINCT CASE
                          WHEN UPPER(TRIM(COALESCE(Response, ''))) = 'YES'
                          THEN Resident_ID END) AS Players_Joined
               FROM Match_Responses
               GROUP BY Match_ID
           ) AS player_counts ON player_counts.Match_ID = m.Match_ID
           WHERE """ + " AND ".join(clauses) +
        " ORDER BY m.Match_Date, m.Start_Time LIMIT 8",
        tuple(params),
    )
    matches = []
    for row in cursor.fetchall():
        start_time = row["Start_Time"]
        if isinstance(start_time, time):
            start_time = start_time.strftime("%H:%M")
        elif start_time is not None:
            start_time = str(start_time)[:5]
        match_date = row["Match_Date"]
        matches.append({
            "match_id": row["Match_ID"],
            "match_url": url_for("match_details", match_id=row["Match_ID"]),
            "sport": row["Sport"],
            "match_date": match_date.isoformat() if match_date else None,
            "start_time": start_time,
            "duration_hours": float(decimal_hours(row["Duration_Hours"])),
            "players_required": int(row["Players_Required"]),
            "players_joined": int(row["Players_Joined"]),
            "spots_left": int(row["Spots_Left"]),
            "facility": row["Facility"],
            "tower_name": row["Tower_Name"],
        })
    return matches


@app.get("/analytics")
def analytics_dashboard():
    """Serve public, aggregated analytics; all underlying actions stay protected."""
    return render_template("analytics.html")


@app.get("/api/analytics")
def analytics_data():
    """Return safe aggregate data for the public JoyQuest dashboard."""
    connection = None
    cursor = None
    try:
        connection = db_connection()
        # Keep the endpoint's database work explicitly read-only.
        connection.commit()
        connection.start_transaction(readonly=True)
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            """SELECT
                   (SELECT COUNT(DISTINCT Resident_ID) FROM Residents) AS Residents,
                   (SELECT COUNT(DISTINCT Tower_ID) FROM Towers) AS Towers,
                   (SELECT COUNT(DISTINCT Flat_ID) FROM Flats) AS Flats,
                   (SELECT COUNT(DISTINCT Sport_ID) FROM Sports) AS Sports,
                   (SELECT COUNT(DISTINCT Match_ID) FROM Matches) AS Matches,
                   (SELECT COUNT(DISTINCT Booking_ID) FROM Bookings) AS Bookings,
                   (SELECT COUNT(DISTINCT Feedback_ID) FROM Feedback) AS Feedback,
                   (SELECT COUNT(DISTINCT CASE
                       WHEN LOWER(TRIM(COALESCE(Booking_Status, ''))) NOT IN
                            ('cancelled', 'canceled', 'rejected')
                       THEN Booking_ID END) FROM Bookings) AS Utilization_Bookings,
                   (SELECT COUNT(*) FROM Matches AS m
                    LEFT JOIN (
                        SELECT Match_ID,
                               COUNT(DISTINCT CASE
                                   WHEN UPPER(TRIM(COALESCE(Response, ''))) = 'YES'
                                   THEN Resident_ID END) AS Players_Joined
                        FROM Match_Responses GROUP BY Match_ID
                    ) AS pc ON pc.Match_ID = m.Match_ID
                    WHERE (m.Match_Date > CURDATE() OR
                           (m.Match_Date = CURDATE() AND m.Start_Time > CURTIME()))
                      AND LOWER(TRIM(COALESCE(m.Match_Status, ''))) NOT IN
                          ('cancelled', 'canceled', 'completed', 'full')
                      AND m.Players_Required IS NOT NULL
                      AND COALESCE(pc.Players_Joined, 0) < m.Players_Required
                   ) AS Available_Upcoming"""
        )
        totals = {key: int(value or 0) for key, value in cursor.fetchone().items()}

        cursor.execute(
            """SELECT s.Sport AS Label,
                      COALESCE(mc.Match_Count, 0) AS Match_Count,
                      COALESCE(ic.Interested_Residents, 0) AS Interested_Residents
               FROM Sports AS s
               LEFT JOIN (
                   SELECT Sport, COUNT(DISTINCT Match_ID) AS Match_Count
                   FROM Matches GROUP BY Sport
               ) AS mc ON mc.Sport = s.Sport
               LEFT JOIN (
                   SELECT Sport, COUNT(DISTINCT Resident_ID) AS Interested_Residents
                   FROM Sports_Interest GROUP BY Sport
               ) AS ic ON ic.Sport = s.Sport
               ORDER BY s.Sport"""
        )
        sport_rows = cursor.fetchall()
        matches_by_sport = [
            {"label": str(row["Label"]), "value": int(row["Match_Count"] or 0)}
            for row in sport_rows
        ]
        interests_by_sport = [
            {"label": str(row["Label"]), "value": int(row["Interested_Residents"] or 0)}
            for row in sport_rows
        ]

        skill_levels = _analytics_buckets(
            cursor,
            """SELECT COALESCE(NULLIF(TRIM(Skill_Level), ''), 'Not recorded') AS Label,
                      COUNT(DISTINCT Resident_ID) AS Value
               FROM Sports_Interest GROUP BY COALESCE(NULLIF(TRIM(Skill_Level), ''), 'Not recorded')
               ORDER BY Value DESC, Label""",
            suppress_small=True,
        )
        interest_levels = _analytics_buckets(
            cursor,
            """SELECT COALESCE(NULLIF(TRIM(Interest_Level), ''), 'Not recorded') AS Label,
                      COUNT(DISTINCT Resident_ID) AS Value
               FROM Sports_Interest GROUP BY COALESCE(NULLIF(TRIM(Interest_Level), ''), 'Not recorded')
               ORDER BY Value DESC, Label""",
            suppress_small=True,
        )

        residents_by_tower = _analytics_buckets(
            cursor,
            """SELECT CONCAT(t.Tower_Name, ' · ', t.Society) AS Label,
                      COUNT(DISTINCT r.Resident_ID) AS Value
               FROM Towers AS t
               LEFT JOIN Residents AS r ON r.Tower_ID = t.Tower_ID
               GROUP BY t.Tower_ID, t.Tower_Name, t.Society
               ORDER BY Value DESC, Label""",
            suppress_small=True,
        )

        resident_gender = _analytics_buckets(
            cursor,
            """SELECT COALESCE(NULLIF(TRIM(Gender), ''), 'Not recorded') AS Label,
                      COUNT(DISTINCT Resident_ID) AS Value
               FROM Residents
               GROUP BY COALESCE(NULLIF(TRIM(Gender), ''), 'Not recorded')
               ORDER BY Value DESC, Label""",
            suppress_small=True,
        )
        resident_age = _analytics_buckets(
            cursor,
            """SELECT CASE
                          WHEN Age IS NULL OR Age < 0 THEN 'Not recorded'
                          WHEN Age < 18 THEN 'Under 18'
                          WHEN Age BETWEEN 18 AND 25 THEN '18–25'
                          WHEN Age BETWEEN 26 AND 35 THEN '26–35'
                          WHEN Age BETWEEN 36 AND 45 THEN '36–45'
                          WHEN Age BETWEEN 46 AND 59 THEN '46–59'
                          ELSE '60+'
                      END AS Label,
                      COUNT(DISTINCT Resident_ID) AS Value
               FROM Residents
               GROUP BY Label
               ORDER BY MIN(Age), Label""",
            suppress_small=True,
        )
        registration_trend = _analytics_buckets(
            cursor,
            """SELECT DATE_FORMAT(Registration_Date, '%Y-%m') AS Label,
                      COUNT(DISTINCT Resident_ID) AS Value
               FROM Residents
               WHERE Registration_Date IS NOT NULL
               GROUP BY DATE_FORMAT(Registration_Date, '%Y-%m')
               ORDER BY Label""",
            suppress_small=True,
        )

        monthly_matches = _analytics_buckets(
            cursor,
            """SELECT DATE_FORMAT(Match_Date, '%Y-%m') AS Label,
                      COUNT(DISTINCT Match_ID) AS Value
               FROM Matches WHERE Match_Date IS NOT NULL
               GROUP BY DATE_FORMAT(Match_Date, '%Y-%m') ORDER BY Label""",
        )
        match_status = _analytics_buckets(
            cursor,
            """SELECT COALESCE(NULLIF(TRIM(Match_Status), ''), 'Not recorded') AS Label,
                      COUNT(DISTINCT Match_ID) AS Value
               FROM Matches
               GROUP BY COALESCE(NULLIF(TRIM(Match_Status), ''), 'Not recorded')
               ORDER BY Value DESC, Label""",
        )
        response_types = _analytics_buckets(
            cursor,
            """SELECT COALESCE(NULLIF(UPPER(TRIM(Response)), ''), 'NOT RECORDED') AS Label,
                      COUNT(*) AS Value
               FROM Match_Responses
               GROUP BY COALESCE(NULLIF(UPPER(TRIM(Response)), ''), 'NOT RECORDED')
               ORDER BY FIELD(Label, 'YES', 'MAYBE', 'NO'), Label""",
        )
        cursor.execute(
            """SELECT COUNT(m.Match_ID) AS Match_Count,
                      AVG(COALESCE(pc.Yes_Count, 0)) AS Average_Yes,
                      SUM(COALESCE(pc.Yes_Count, 0)) AS Total_Yes
               FROM Matches AS m
               LEFT JOIN (
                   SELECT Match_ID,
                          COUNT(DISTINCT CASE
                              WHEN UPPER(TRIM(COALESCE(Response, ''))) = 'YES'
                              THEN Resident_ID END) AS Yes_Count
                   FROM Match_Responses GROUP BY Match_ID
               ) AS pc ON pc.Match_ID = m.Match_ID
               WHERE LOWER(TRIM(COALESCE(m.Match_Status, ''))) NOT IN ('cancelled', 'canceled')"""
        )
        yes_row = cursor.fetchone()
        yes_match_average = {
            "match_count": int(yes_row["Match_Count"] or 0),
            "average": float(yes_row["Average_Yes"]) if yes_row["Average_Yes"] is not None else None,
            "total_yes": int(yes_row["Total_Yes"] or 0),
        }

        cursor.execute(
            """SELECT Facility_Name AS Label,
                      COUNT(DISTINCT CASE
                          WHEN LOWER(TRIM(COALESCE(b.Booking_Status, ''))) NOT IN
                               ('cancelled', 'canceled', 'rejected')
                          THEN b.Booking_ID END) AS Booking_Count,
                      COALESCE(SUM(CASE
                          WHEN LOWER(TRIM(COALESCE(b.Booking_Status, ''))) NOT IN
                               ('cancelled', 'canceled', 'rejected')
                          THEN COALESCE(b.Duration_Hours, 0) ELSE 0 END), 0) AS Booked_Hours,
                      AVG(CASE
                          WHEN LOWER(TRIM(COALESCE(b.Booking_Status, ''))) NOT IN
                               ('cancelled', 'canceled', 'rejected')
                          THEN b.Duration_Hours END) AS Average_Duration
               FROM (SELECT DISTINCT Facility_Name FROM Facilities) AS facilities
               LEFT JOIN Bookings AS b ON b.Facility = facilities.Facility_Name
               GROUP BY facilities.Facility_Name
               ORDER BY facilities.Facility_Name"""
        )
        facility_rows = cursor.fetchall()
        facility_utilization = [
            {
                "label": str(row["Label"]),
                "bookings": int(row["Booking_Count"] or 0),
                "hours": float(row["Booked_Hours"] or 0),
                "average_duration": float(row["Average_Duration"]) if row["Average_Duration"] is not None else None,
            }
            for row in facility_rows
        ]
        active_booking_total = sum(row["bookings"] for row in facility_utilization)
        booking_share = [
            {
                "label": row["label"],
                "value": round(row["bookings"] * 100 / active_booking_total, 2) if active_booking_total else 0,
            }
            for row in facility_utilization
        ]
        booked_hours = [
            {"label": row["label"], "value": round(row["hours"], 2)}
            for row in facility_utilization
        ]
        average_duration = [
            {"label": row["label"], "value": round(row["average_duration"], 2) if row["average_duration"] is not None else None}
            for row in facility_utilization
        ]
        facility_utilization_counts = [
            {"label": row["label"], "value": row["bookings"]}
            for row in facility_utilization
        ]
        booking_status = _analytics_buckets(
            cursor,
            """SELECT COALESCE(NULLIF(TRIM(Booking_Status), ''), 'Not recorded') AS Label,
                      COUNT(DISTINCT Booking_ID) AS Value
               FROM Bookings
               GROUP BY COALESCE(NULLIF(TRIM(Booking_Status), ''), 'Not recorded')
               ORDER BY Value DESC, Label""",
        )
        monthly_bookings = _analytics_buckets(
            cursor,
            """SELECT DATE_FORMAT(Booking_Date, '%Y-%m') AS Label,
                      COUNT(DISTINCT Booking_ID) AS Value
               FROM Bookings
               WHERE Booking_Date IS NOT NULL
                 AND LOWER(TRIM(COALESCE(Booking_Status, ''))) NOT IN
                     ('cancelled', 'canceled', 'rejected')
               GROUP BY DATE_FORMAT(Booking_Date, '%Y-%m')
               ORDER BY Label""",
        )

        feedback_rating_counts = _analytics_buckets(
            cursor,
            """SELECT CAST(Rating AS CHAR) AS Label, COUNT(*) AS Value
               FROM Feedback WHERE Rating IS NOT NULL
               GROUP BY Rating ORDER BY Rating""",
            suppress_small=True,
        )
        feedback_experience = _analytics_buckets(
            cursor,
            """SELECT COALESCE(NULLIF(TRIM(Experience), ''), 'Not recorded') AS Label,
                      COUNT(DISTINCT Feedback_ID) AS Value
               FROM Feedback
               GROUP BY COALESCE(NULLIF(TRIM(Experience), ''), 'Not recorded')
               ORDER BY Value DESC, Label""",
            suppress_small=True,
        )
        cursor.execute(
            """SELECT AVG(Rating) AS Average_Rating, COUNT(Rating) AS Rated_Feedback,
                      MIN(Rating) AS Minimum_Rating, MAX(Rating) AS Maximum_Rating,
                      COUNT(DISTINCT Resident_ID) AS Feedback_Residents
               FROM Feedback"""
        )
        feedback_metrics = cursor.fetchone()
        feedback_summary = {
            "average_rating": float(feedback_metrics["Average_Rating"]) if feedback_metrics["Average_Rating"] is not None else None,
            "rated_feedback": int(feedback_metrics["Rated_Feedback"] or 0),
            "minimum_rating": feedback_metrics["Minimum_Rating"],
            "maximum_rating": feedback_metrics["Maximum_Rating"],
            "unique_residents": int(feedback_metrics["Feedback_Residents"] or 0),
        }

        chart_buckets = {
            "skill_levels": skill_levels,
            "interest_levels": interest_levels,
            "residents_by_tower": residents_by_tower,
            "resident_gender": resident_gender,
            "resident_age": resident_age,
            "registration_trend": registration_trend,
            "monthly_matches": monthly_matches,
            "match_status": match_status,
            "response_types": response_types,
            "booking_status": booking_status,
            "monthly_bookings": monthly_bookings,
            "feedback_rating_counts": feedback_rating_counts,
            "feedback_experience": feedback_experience,
        }
        charts = {
            key: bucket["items"] for key, bucket in chart_buckets.items()
        }
        charts.update({
            "matches_by_sport": matches_by_sport,
            "interests_by_sport": interests_by_sport,
            "facility_utilization": facility_utilization_counts,
            "booked_hours": booked_hours,
            "booking_share": booking_share,
            "average_duration": average_duration,
        })
        suppressed = [key for key, bucket in chart_buckets.items() if bucket["suppressed"]]

        payload = {
            "kpis": totals,
            "charts": charts,
            "suppressed_charts": suppressed,
            "yes_per_match": yes_match_average,
            "feedback": feedback_summary,
            "upcoming_matches": _upcoming_analytics_matches(cursor),
        }
        return jsonify(payload)
    except DatabaseUnavailable:
        return jsonify({"error": "Analytics are temporarily unavailable. Please try again shortly."}), 503
    except mysql.connector.Error as exc:
        app.logger.error("Analytics query failed (%s).", type(exc).__name__)
        return jsonify({"error": "Analytics are temporarily unavailable. Please try again shortly."}), 503
    except Exception as exc:
        app.logger.error("Analytics response could not be prepared (%s).", type(exc).__name__)
        return jsonify({"error": "Analytics could not be loaded. Please try again."}), 500
    finally:
        if cursor is not None:
            cursor.close()
        if connection is not None and connection.in_transaction:
            connection.rollback()


@app.get("/api/analytics/upcoming")
def analytics_upcoming_matches():
    """Find actual upcoming matches for one existing sport or all sports."""
    connection = None
    cursor = None
    sport = request.args.get("sport", "").strip()
    try:
        connection = db_connection()
        connection.commit()
        connection.start_transaction(readonly=True)
        cursor = connection.cursor(dictionary=True)
        if sport:
            cursor.execute("SELECT 1 FROM Sports WHERE Sport = %s", (sport,))
            if not cursor.fetchone():
                return jsonify({"error": "Choose a sport listed in JoyQuest."}), 400
        return jsonify({"matches": _upcoming_analytics_matches(cursor, sport or None)})
    except DatabaseUnavailable:
        return jsonify({"error": "Upcoming matches are temporarily unavailable."}), 503
    except mysql.connector.Error as exc:
        app.logger.error("Upcoming analytics query failed (%s).", type(exc).__name__)
        return jsonify({"error": "Upcoming matches are temporarily unavailable."}), 503
    except Exception as exc:
        app.logger.error("Upcoming analytics response failed (%s).", type(exc).__name__)
        return jsonify({"error": "Upcoming matches could not be loaded."}), 500
    finally:
        if cursor is not None:
            cursor.close()
        if connection is not None and connection.in_transaction:
            connection.rollback()


@app.get("/health")
def health():
    """Simple connection check for local setup and troubleshooting."""
    try:
        cursor = db_connection().cursor()
        cursor.execute("SELECT DATABASE(), 1")
        database_name, _ = cursor.fetchone()
        cursor.close()
        return jsonify({"status": "ok", "database": database_name}), 200
    except DatabaseUnavailable:
        return jsonify({"status": "unavailable", "database": "joyquest"}), 503


@app.get("/api/facilities/availability")
@login_required
def facility_availability_api():
    """List every facility and whether it can host the requested time slot."""
    sport = request.args.get("sport", "").strip()
    date_raw = request.args.get("booking_date", "").strip()
    time_raw = request.args.get("start_time", "").strip()
    duration_raw = request.args.get("duration", "").strip()
    try:
        booking_date = date.fromisoformat(date_raw)
        start_time = datetime.strptime(time_raw, "%H:%M").time()
        duration = Decimal(duration_raw)
        if not sport:
            raise ValueError("Choose a sport first.")
        if booking_date < date.today() or (
            booking_date == date.today()
            and datetime.combine(booking_date, start_time) <= datetime.now()
        ):
            raise ValueError("Choose a future date and time.")
        if duration < Decimal("0.25") or duration > Decimal("12"):
            raise ValueError("Duration must be between 0.25 and 12 hours.")
    except (ValueError, InvalidOperation, TypeError) as exc:
        return jsonify({"error": str(exc) or "Enter a valid date, time, and duration."}), 400

    connection = db_connection()
    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute("SELECT 1 FROM Sports WHERE Sport = %s", (sport,))
        if not cursor.fetchone():
            connection.rollback()
            return jsonify({"error": "Choose a sport from the JoyQuest sports list."}), 400
        cursor.execute(
            "SELECT Facility_Name, Facility_Type, Capacity FROM Facilities ORDER BY Facility_Name"
        )
        facility_rows = cursor.fetchall()
        results = []
        for facility_row in facility_rows:
            facility_name = facility_row["Facility_Name"]
            details = facility_availability_details(
                connection, facility_name, booking_date, start_time, duration
            )
            conflict_start = details["conflict_start"]
            conflict_end = details["conflict_end"]
            results.append({
                "name": facility_name,
                "type": facility_row["Facility_Type"],
                "capacity": facility_row["Capacity"],
                "available": details["available"],
                "conflict": (
                    {
                        "start_date": conflict_start.date().isoformat(),
                        "start_time": conflict_start.strftime("%H:%M"),
                        "end_date": conflict_end.date().isoformat(),
                        "end_time": conflict_end.strftime("%H:%M"),
                    }
                    if conflict_start and conflict_end else None
                ),
            })
        connection.rollback()
        return jsonify({"sport": sport, "facilities": results})
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor.close()


@app.get("/")
def home():
    sports = []
    db_online = True
    try:
        cursor = db_connection().cursor(dictionary=True)
        cursor.execute("SELECT Sport_ID, Sport FROM Sports ORDER BY Sport")
        sports = cursor.fetchall()
        cursor.close()
    except DatabaseUnavailable:
        db_online = False
    return render_template("index.html", sports=sports, db_online=db_online)


@app.get("/api/residents/<resident_id>/availability")
def resident_availability(resident_id):
    resident_id = resident_id.strip().upper()
    if not resident_id or len(resident_id) > 10:
        return jsonify({"exists": False, "registered": False, "message": "Enter a valid Resident ID."})
    try:
        cursor = db_connection().cursor()
    except DatabaseUnavailable:
        return jsonify({"exists": False, "registered": False, "message": "The resident list is unavailable right now."}), 503
    try:
        cursor.execute("SELECT 1 FROM Residents WHERE Resident_ID = %s", (resident_id,))
        exists = cursor.fetchone() is not None
        registered = False
        if exists:
            cursor.execute("SELECT 1 FROM User_Accounts WHERE Resident_ID = %s", (resident_id,))
            registered = cursor.fetchone() is not None
        if not exists:
            message = "Resident ID not found in JoyQuest."
        elif registered:
            message = "This Resident ID is already registered."
        else:
            message = "Resident ID verified. You can create an account."
        return jsonify({"exists": exists, "registered": registered, "message": message})
    finally:
        cursor.close()


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        resident_id = request.form.get("resident_id", "").strip().upper()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        if not resident_id or len(resident_id) > 10:
            flash("Enter a valid Resident ID.", "error")
            return render_template("register.html", resident_id=resident_id)
        if len(password) < 8:
            flash("Choose a password with at least 8 characters.", "error")
            return render_template("register.html", resident_id=resident_id)
        if password != confirm_password:
            flash("The passwords do not match.", "error")
            return render_template("register.html", resident_id=resident_id)

        cursor = db_connection().cursor()
        try:
            cursor.execute("SELECT 1 FROM Residents WHERE Resident_ID = %s", (resident_id,))
            if not cursor.fetchone():
                flash("Resident ID not found in JoyQuest.", "error")
                return render_template("register.html", resident_id=resident_id)
            cursor.execute("SELECT 1 FROM User_Accounts WHERE Resident_ID = %s", (resident_id,))
            if cursor.fetchone():
                flash("This Resident ID is already registered.", "error")
                return render_template("register.html", resident_id=resident_id)
            cursor.execute(
                "INSERT INTO User_Accounts (Resident_ID, Password_Hash) VALUES (%s, %s)",
                (resident_id, generate_password_hash(password)),
            )
            db_connection().commit()
            flash("Your JoyQuest account is ready. Log in to continue.", "success")
            return redirect(url_for("login"))
        except mysql.connector.IntegrityError:
            db_connection().rollback()
            flash("This Resident ID is already registered.", "error")
        finally:
            cursor.close()
    return render_template("register.html", resident_id="")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        resident_id = request.form.get("resident_id", "").strip().upper()
        password = request.form.get("password", "")
        cursor = db_connection().cursor(dictionary=True)
        try:
            cursor.execute(
                """SELECT a.Password_Hash, r.Resident_ID, r.Resident_Name,
                          r.Tower_ID, r.Flat_No, r.Age, r.Gender
                   FROM User_Accounts AS a
                   INNER JOIN Residents AS r ON r.Resident_ID = a.Resident_ID
                   WHERE a.Resident_ID = %s AND a.Is_Active = TRUE""",
                (resident_id,),
            )
            account = cursor.fetchone()
            if not account or not check_password_hash(account["Password_Hash"], password):
                flash("Resident ID or password is incorrect.", "error")
                return render_template("login.html", resident_id=resident_id)
            session.clear()
            session["csrf_token"] = secrets.token_urlsafe(32)
            session["resident_id"] = account["Resident_ID"]
            session["resident_name"] = account["Resident_Name"]
            session.permanent = True
            flash(f"Welcome back, {account['Resident_Name']}.", "success")
            return redirect(url_for("dashboard"))
        finally:
            cursor.close()
    return render_template("login.html", resident_id="")


@app.post("/logout")
@login_required
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("home"))


@app.get("/dashboard")
@login_required
def dashboard():
    resident = g.current_resident
    cursor = db_connection().cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT COUNT(*) AS total FROM Sports_Interest WHERE Resident_ID = %s",
            (resident["Resident_ID"],),
        )
        my_sports = cursor.fetchone()["total"]
        cursor.execute(
            """SELECT COUNT(DISTINCT m.Match_ID) AS total
               FROM Matches AS m
               WHERE (m.Organizer_ID = %s OR m.Match_ID IN (
                   SELECT mr.Match_ID FROM Match_Responses AS mr
                   WHERE mr.Resident_ID = %s AND UPPER(mr.Response) = 'YES'
               ))
               AND m.Match_Date >= CURDATE()
               AND (m.Match_Date > CURDATE() OR m.Start_Time > CURTIME())
               AND LOWER(COALESCE(m.Match_Status, '')) NOT IN ('cancelled', 'canceled', 'completed')""",
            (resident["Resident_ID"], resident["Resident_ID"]),
        )
        upcoming_matches = cursor.fetchone()["total"]
        cursor.execute(
            """SELECT COUNT(DISTINCT Match_ID) AS total FROM Match_Responses
               WHERE Resident_ID = %s AND UPPER(Response) = 'YES'""",
            (resident["Resident_ID"],),
        )
        joined_matches = cursor.fetchone()["total"]
        cursor.execute(
            "SELECT COUNT(*) AS total FROM Bookings WHERE Organizer_ID = %s",
            (resident["Resident_ID"],),
        )
        booking_count = cursor.fetchone()["total"]
        cursor.execute(
            """SELECT Sport, Skill_Level, Interest_Level
               FROM Sports_Interest WHERE Resident_ID = %s ORDER BY Sport""",
            (resident["Resident_ID"],),
        )
        interests = cursor.fetchall()
    finally:
        cursor.close()
    stats = {
        "my_sports": my_sports,
        "upcoming_matches": upcoming_matches,
        "joined_matches": joined_matches,
        "bookings": booking_count,
    }
    return render_template("dashboard.html", resident=resident, stats=stats, interests=interests)


@app.get("/directory")
@login_required
def society_directory():
    """Show towers and their live flat counts from the existing database."""
    cursor = db_connection().cursor(dictionary=True)
    try:
        cursor.execute(
            """SELECT t.Tower_ID, t.Tower_Name, t.Society,
                      COUNT(f.Flat_ID) AS Flat_Count
               FROM Towers AS t
               LEFT JOIN Flats AS f ON f.Tower_ID = t.Tower_ID
               GROUP BY t.Tower_ID, t.Tower_Name, t.Society
               ORDER BY t.Tower_Name, t.Tower_ID"""
        )
        towers = cursor.fetchall()
    finally:
        cursor.close()
    return render_template("directory.html", towers=towers)


@app.get("/directory/tower/<tower_id>")
@login_required
def directory_tower(tower_id):
    """Show only the flats belonging to the selected existing tower."""
    cursor = db_connection().cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT Tower_ID, Tower_Name, Society FROM Towers WHERE Tower_ID = %s",
            (tower_id,),
        )
        tower = cursor.fetchone()
        if not tower:
            return render_template("error.html", title="Tower not found."), 404
        cursor.execute(
            """SELECT Flat_ID, Flat_No
               FROM Flats
               WHERE Tower_ID = %s
               ORDER BY Flat_No, Flat_ID""",
            (tower["Tower_ID"],),
        )
        flats = cursor.fetchall()
    finally:
        cursor.close()
    return render_template("directory_tower.html", tower=tower, flats=flats)


@app.get("/directory/tower/<tower_id>/flat/<flat_id>")
@login_required
def directory_flat(tower_id, flat_id):
    """Show residents and sports for one flat, without sensitive profile fields."""
    cursor = db_connection().cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT Tower_ID, Tower_Name, Society FROM Towers WHERE Tower_ID = %s",
            (tower_id,),
        )
        tower = cursor.fetchone()
        if not tower:
            return render_template("error.html", title="Tower not found."), 404
        cursor.execute(
            """SELECT Flat_ID, Flat_No
               FROM Flats
               WHERE Flat_ID = %s AND Tower_ID = %s""",
            (flat_id, tower["Tower_ID"]),
        )
        flat = cursor.fetchone()
        if not flat:
            return render_template("error.html", title="Flat not found."), 404
        cursor.execute(
            """SELECT r.Resident_ID, r.Resident_Name,
                      GROUP_CONCAT(DISTINCT si.Sport ORDER BY si.Sport SEPARATOR ' • ') AS Sports
               FROM Residents AS r
               LEFT JOIN Sports_Interest AS si ON si.Resident_ID = r.Resident_ID
               WHERE r.Flat_ID = %s AND r.Tower_ID = %s
               GROUP BY r.Resident_ID, r.Resident_Name
               ORDER BY r.Resident_Name, r.Resident_ID""",
            (flat["Flat_ID"], tower["Tower_ID"]),
        )
        residents = cursor.fetchall()
    finally:
        cursor.close()
    return render_template(
        "directory_flat.html", tower=tower, flat=flat, residents=residents
    )


@app.get("/profile")
@login_required
def profile():
    resident = g.current_resident
    cursor = db_connection().cursor(dictionary=True)
    try:
        cursor.execute(
            """SELECT Sport, Skill_Level, Interest_Level FROM Sports_Interest
               WHERE Resident_ID = %s ORDER BY Sport""",
            (resident["Resident_ID"],),
        )
        interests = cursor.fetchall()
    finally:
        cursor.close()
    return render_template("profile.html", resident=resident, interests=interests)


@app.route("/sports", methods=["GET", "POST"])
def sports():
    resident_id = session.get("resident_id")
    if request.method == "POST" and not resident_id:
        flash("Log in to save your sports interests.", "info")
        return redirect(url_for("login"))
    connection = db_connection()
    cursor = connection.cursor(dictionary=True)
    levels = {"Beginner", "Intermediate", "Advanced"}
    interests = {"Low", "Medium", "High"}
    try:
        cursor.execute("SELECT Sport_ID, Sport FROM Sports ORDER BY Sport")
        all_sports = cursor.fetchall()
        if request.method == "POST":
            connection.commit()
            cursor.execute(
                "SELECT Resident_ID FROM Residents WHERE Resident_ID = %s FOR UPDATE",
                (resident_id,),
            )
            if not cursor.fetchone():
                connection.rollback()
                session.clear()
                flash("Your resident profile could not be found. Please log in again.", "error")
                return redirect(url_for("login"))
            for sport_row in all_sports:
                sport_name = sport_row["Sport"]
                selected = request.form.get(f"interested_{sport_row['Sport_ID']}") == "on"
                cursor.execute(
                    "SELECT Interest_ID FROM Sports_Interest WHERE Resident_ID = %s AND Sport = %s",
                    (resident_id, sport_name),
                )
                existing_rows = cursor.fetchall()
                if not selected:
                    if existing_rows:
                        cursor.execute(
                            "DELETE FROM Sports_Interest WHERE Resident_ID = %s AND Sport = %s",
                            (resident_id, sport_name),
                        )
                    continue
                skill_level = request.form.get(f"skill_{sport_row['Sport_ID']}", "")
                interest_level = request.form.get(f"interest_{sport_row['Sport_ID']}", "")
                if skill_level not in levels or interest_level not in interests:
                    connection.rollback()
                    flash(f"Choose a valid skill and interest level for {sport_name}.", "error")
                    return redirect(url_for("sports"))
                if existing_rows:
                    cursor.execute(
                        """UPDATE Sports_Interest SET Skill_Level = %s, Interest_Level = %s
                           WHERE Resident_ID = %s AND Sport = %s""",
                        (skill_level, interest_level, resident_id, sport_name),
                    )
                else:
                    cursor.execute(
                        """INSERT INTO Sports_Interest
                           (Interest_ID, Resident_ID, Sport, Skill_Level, Interest_Level)
                           VALUES (%s, %s, %s, %s, %s)""",
                        (make_id("I", 14), resident_id, sport_name, skill_level, interest_level),
                    )
            connection.commit()
            flash("Your sports interests have been saved.", "success")
            return redirect(url_for("sports"))

        current_interests = {}
        if resident_id:
            cursor.execute(
                """SELECT Sport, Skill_Level, Interest_Level FROM Sports_Interest
                   WHERE Resident_ID = %s""",
                (resident_id,),
            )
            current_interests = {row["Sport"]: row for row in cursor.fetchall()}
    finally:
        cursor.close()
    return render_template(
        "sports.html", sports=all_sports, current_interests=current_interests,
        skill_levels=sorted(levels), interest_levels=sorted(interests),
    )


@app.get("/matches")
@login_required
def matches():
    cursor = db_connection().cursor(dictionary=True)
    try:
        cursor.execute("SELECT Sport FROM Sports ORDER BY Sport")
        sport_options = [row["Sport"] for row in cursor.fetchall()]
        cursor.execute("SELECT DISTINCT Tower_ID FROM Matches WHERE Tower_ID IS NOT NULL ORDER BY Tower_ID")
        tower_options = [row["Tower_ID"] for row in cursor.fetchall()]
        clauses = [
            "(m.Match_Date > CURDATE() OR (m.Match_Date = CURDATE() AND m.Start_Time > CURTIME()))",
            "LOWER(COALESCE(m.Match_Status, '')) NOT IN ('cancelled', 'canceled', 'completed')",
        ]
        params = []
        sport = request.args.get("sport", "").strip()
        match_date = request.args.get("date", "").strip()
        tower = request.args.get("tower", "").strip()
        skill = request.args.get("skill", "").strip()
        available_only = request.args.get("available") == "1"
        if sport and sport in sport_options:
            clauses.append("m.Sport = %s")
            params.append(sport)
        if match_date:
            try:
                date.fromisoformat(match_date)
                clauses.append("m.Match_Date = %s")
                params.append(match_date)
            except ValueError:
                match_date = ""
        if tower and tower in tower_options:
            clauses.append("m.Tower_ID = %s")
            params.append(tower)
        if skill in {"Beginner", "Intermediate", "Advanced"}:
            clauses.append(
                """EXISTS (SELECT 1 FROM Sports_Interest AS si
                   WHERE si.Resident_ID = m.Organizer_ID AND si.Sport = m.Sport
                     AND LOWER(si.Skill_Level) = LOWER(%s))"""
            )
            params.append(skill)
        if available_only:
            clauses.append(
                """(SELECT COUNT(DISTINCT available_response.Resident_ID) FROM Match_Responses AS available_response
                   WHERE available_response.Match_ID = m.Match_ID
                     AND UPPER(available_response.Response) = 'YES') < m.Players_Required"""
            )
        cursor.execute(
            """SELECT m.Match_ID, m.Sport, m.Match_Date, m.Start_Time,
                      m.Duration_Hours, m.Players_Required, m.Entry_Fee,
                      m.Facility, m.Match_Status, m.Tower_ID,
                      r.Resident_Name AS Organizer_Name,
                      (SELECT COUNT(DISTINCT joined_response.Resident_ID) FROM Match_Responses AS joined_response
                       WHERE joined_response.Match_ID = m.Match_ID
                         AND UPPER(joined_response.Response) = 'YES') AS Players_Joined
               FROM Matches AS m
               LEFT JOIN Residents AS r ON r.Resident_ID = m.Organizer_ID
               WHERE """ + " AND ".join(clauses) + " ORDER BY m.Match_Date, m.Start_Time",
            tuple(params),
        )
        match_rows = cursor.fetchall()
    finally:
        cursor.close()
    return render_template(
        "matches.html", matches=match_rows, sport_options=sport_options,
        tower_options=tower_options, filters={
            "sport": sport, "date": match_date, "tower": tower,
            "skill": skill, "available": available_only,
        },
    )


@app.route("/matches/create", methods=["GET", "POST"])
@login_required
def create_match():
    resident = g.current_resident
    cursor = db_connection().cursor(dictionary=True)
    try:
        cursor.execute("SELECT Sport FROM Sports ORDER BY Sport")
        sport_options = [row["Sport"] for row in cursor.fetchall()]
        cursor.execute("SELECT Facility_Name, Facility_Type, Capacity FROM Facilities ORDER BY Facility_Name")
        facilities = cursor.fetchall()
    finally:
        cursor.close()
    # The option-list reads above start a connector transaction; begin the
    # reservation transaction with a clean connection state.
    db_connection().commit()

    if request.method == "POST":
        sport = request.form.get("sport", "").strip()
        match_date_raw = request.form.get("match_date", "").strip()
        start_time_raw = request.form.get("start_time", "").strip()
        facility = request.form.get("facility", "").strip()
        try:
            match_date = date.fromisoformat(match_date_raw)
            start_time = datetime.strptime(start_time_raw, "%H:%M").time()
            duration = Decimal(request.form.get("duration", ""))
            players_required = int(request.form.get("players_required", ""))
            entry_fee = Decimal(request.form.get("entry_fee", "0")).quantize(Decimal("0.01"))
            if match_date < date.today() or (
                match_date == date.today() and datetime.combine(match_date, start_time) <= datetime.now()
            ):
                raise ValueError("Choose a future date and time.")
            if duration < Decimal("0.25") or duration > Decimal("12"):
                raise ValueError("Duration must be between 0.25 and 12 hours.")
            if players_required < 1 or players_required > 100:
                raise ValueError("Players required must be between 1 and 100.")
            if entry_fee < 0 or entry_fee > Decimal("99999999.99"):
                raise ValueError("Enter a valid non-negative entry fee.")
            if sport not in sport_options:
                raise ValueError("Choose a sport from the JoyQuest sports list.")
            if facility not in {row["Facility_Name"] for row in facilities}:
                raise ValueError("Choose a facility from the JoyQuest facilities list.")
        except (ValueError, InvalidOperation, TypeError) as exc:
            flash(str(exc) or "Check the match date, time, duration, players, and fee.", "error")
            return render_template(
                "create_match.html", sports=sport_options, facilities=facilities,
                form=request.form,
            )

        connection = db_connection()
        try:
            connection.commit()
            connection.start_transaction()
            if not facility_is_available(connection, facility, match_date, start_time, duration):
                connection.rollback()
                flash("That facility is already booked for an overlapping time.", "error")
                return render_template(
                    "create_match.html", sports=sport_options, facilities=facilities,
                    form=request.form,
                )
            match_id = make_id("M", 9)
            booking_id = make_id("B", 14)
            cursor = connection.cursor()
            try:
                cursor.execute(
                    """INSERT INTO Matches
                       (Match_ID, Organizer_ID, Society, Tower_ID, Sport, Match_Date,
                        Start_Time, Duration_Hours, Players_Required, Entry_Fee,
                        Facility, Match_Status)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        match_id, resident["Resident_ID"], "JoyQuest", resident["Tower_ID"],
                        sport, match_date, start_time, duration, players_required,
                        entry_fee, facility, "Open",
                    ),
                )
                # The host participates automatically and uses one of the
                # Players_Required spots. Update an existing row if present;
                # otherwise create exactly one YES response for the host.
                cursor.execute(
                    """SELECT Response_ID FROM Match_Responses
                       WHERE Match_ID = %s AND Resident_ID = %s
                       ORDER BY Response_Time LIMIT 1 FOR UPDATE""",
                    (match_id, resident["Resident_ID"]),
                )
                organizer_response = cursor.fetchone()
                cursor.execute(
                    """SELECT Skill_Level FROM Sports_Interest
                       WHERE Resident_ID = %s AND Sport = %s
                       ORDER BY Interest_ID LIMIT 1""",
                    (resident["Resident_ID"], sport),
                )
                organizer_skill = cursor.fetchone()
                skill_level = organizer_skill[0] if organizer_skill else None
                if organizer_response:
                    cursor.execute(
                        """UPDATE Match_Responses
                           SET Response = 'YES', Response_Time = NOW(), Skill_Level = %s
                           WHERE Match_ID = %s AND Resident_ID = %s""",
                        (skill_level, match_id, resident["Resident_ID"]),
                    )
                else:
                    cursor.execute(
                        """INSERT INTO Match_Responses
                           (Response_ID, Match_ID, Resident_ID, Response, Response_Time, Skill_Level)
                           VALUES (%s, %s, %s, 'YES', NOW(), %s)""",
                        (make_id("R", 14), match_id, resident["Resident_ID"], skill_level),
                    )
                # Creating a match reserves its selected facility in Bookings too.
                cursor.execute(
                    """INSERT INTO Bookings
                       (Booking_ID, Match_ID, Organizer_ID, Facility, Sport, Booking_Date,
                        Start_Time, Duration_Hours, Total_Amount, Booking_Status)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        booking_id, match_id, resident["Resident_ID"], facility, sport,
                        match_date, start_time, duration, Decimal("0.00"), "Confirmed",
                    ),
                )
                cursor.execute(
                    """SELECT DISTINCT Resident_ID FROM Sports_Interest
                       WHERE Sport = %s AND Resident_ID <> %s""",
                    (sport, resident["Resident_ID"]),
                )
                interested_residents = [row[0] for row in cursor.fetchall()]
                if interested_residents:
                    title = f"New {sport} match available"
                    message = (
                        f"Resident {resident['Resident_Name']} created a {sport} match on "
                        f"{match_date.strftime('%d %B')} at {start_time.strftime('%I:%M %p').lstrip('0')}."
                    )
                    cursor.executemany(
                        """INSERT INTO Notifications
                           (Notification_ID, Resident_ID, Match_ID, Title, Message)
                           VALUES (%s, %s, %s, %s, %s)""",
                        [
                            (make_id("N", 14), interested_id, match_id, title, message)
                            for interested_id in interested_residents
                        ],
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                cursor.close()
            flash(f"Match {match_id} has been created and the facility reserved.", "success")
            return redirect(url_for("match_details", match_id=match_id))
        except mysql.connector.Error:
            connection.rollback()
            raise
    requested_sport = request.args.get("sport", "").strip()
    initial_form = {"sport": requested_sport} if requested_sport in sport_options else {}
    return render_template(
        "create_match.html", sports=sport_options, facilities=facilities, form=initial_form
    )


@app.get("/matches/<match_id>")
@login_required
def match_details(match_id):
    cursor = db_connection().cursor(dictionary=True)
    try:
        cursor.execute(
            """SELECT m.*, r.Resident_Name AS Organizer_Name
               FROM Matches AS m
               LEFT JOIN Residents AS r ON r.Resident_ID = m.Organizer_ID
               WHERE m.Match_ID = %s""",
            (match_id,),
        )
        match = cursor.fetchone()
        if not match:
            abort(404)
        cursor.execute(
            """SELECT mr.Response_ID, mr.Resident_ID, r.Resident_Name,
                      mr.Response, mr.Response_Time, mr.Skill_Level
               FROM Match_Responses AS mr
               LEFT JOIN Residents AS r ON r.Resident_ID = mr.Resident_ID
               WHERE mr.Match_ID = %s
               ORDER BY FIELD(UPPER(mr.Response), 'YES', 'MAYBE', 'NO'), mr.Response_Time""",
            (match_id,),
        )
        responses = cursor.fetchall()
        own_response = next(
            (row for row in responses if row["Resident_ID"] == g.current_resident["Resident_ID"]),
            None,
        )
        players_joined = len({
            row["Resident_ID"] for row in responses
            if str(row["Response"]).upper() == "YES"
        })
    finally:
        cursor.close()
    match_end = datetime.combine(match["Match_Date"], mysql_time_as_time(match["Start_Time"])) + timedelta(
        minutes=int(decimal_hours(match["Duration_Hours"]) * Decimal(60))
    )
    can_complete = (
        match["Organizer_ID"] == g.current_resident["Resident_ID"]
        and match_end <= datetime.now()
        and str(match["Match_Status"] or "").lower() not in {"cancelled", "canceled", "completed"}
    )
    can_cancel = (
        match["Organizer_ID"] == g.current_resident["Resident_ID"]
        and str(match["Match_Status"] or "").strip().lower() not in {"cancelled", "canceled", "completed"}
    )
    return render_template(
        "match_details.html", match=match, responses=responses,
        own_response=own_response, players_joined=players_joined,
        can_complete=can_complete, can_cancel=can_cancel,
    )


@app.post("/matches/<match_id>/complete")
@login_required
def complete_match(match_id):
    connection = db_connection()
    cursor = connection.cursor(dictionary=True)
    try:
        connection.commit()
        connection.start_transaction()
        cursor.execute("SELECT Organizer_ID, Match_Date, Start_Time, Duration_Hours, Match_Status FROM Matches WHERE Match_ID = %s FOR UPDATE", (match_id,))
        match = cursor.fetchone()
        if not match:
            connection.rollback()
            abort(404)
        if match["Organizer_ID"] != g.current_resident["Resident_ID"]:
            connection.rollback()
            abort(403)
        match_end = datetime.combine(match["Match_Date"], mysql_time_as_time(match["Start_Time"])) + timedelta(
            minutes=int(decimal_hours(match["Duration_Hours"]) * Decimal(60))
        )
        status = str(match["Match_Status"] or "").lower()
        if status in {"cancelled", "canceled", "completed"}:
            connection.rollback()
            flash("This match is already closed.", "info")
            return redirect(url_for("match_details", match_id=match_id))
        if match_end > datetime.now():
            connection.rollback()
            flash("A match can be marked completed after its scheduled end time.", "error")
            return redirect(url_for("match_details", match_id=match_id))
        cursor.execute("UPDATE Matches SET Match_Status = 'Completed' WHERE Match_ID = %s", (match_id,))
        cursor.execute(
            "UPDATE Bookings SET Booking_Status = 'Completed' WHERE Match_ID = %s",
            (match_id,),
        )
        connection.commit()
        flash("Match completed. Participants can now leave feedback.", "success")
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor.close()
    return redirect(url_for("match_details", match_id=match_id))


@app.post("/matches/<match_id>/cancel")
@login_required
def cancel_match(match_id):
    """Cancel a match without deleting its analytics/history records."""
    connection = db_connection()
    cursor = connection.cursor(dictionary=True)
    resident = g.current_resident
    try:
        connection.commit()
        connection.start_transaction()
        cursor.execute(
            """SELECT Organizer_ID, Sport, Match_Date, Start_Time, Facility, Match_Status
               FROM Matches WHERE Match_ID = %s FOR UPDATE""",
            (match_id,),
        )
        match = cursor.fetchone()
        if not match:
            connection.rollback()
            abort(404)
        if match["Organizer_ID"] != resident["Resident_ID"]:
            connection.rollback()
            abort(403)

        status = str(match["Match_Status"] or "").strip().lower()
        if status in {"cancelled", "canceled"}:
            connection.rollback()
            flash("This match has already been cancelled.", "info")
            return redirect(url_for("match_details", match_id=match_id))
        if status == "completed":
            connection.rollback()
            flash("A completed match cannot be cancelled.", "error")
            return redirect(url_for("match_details", match_id=match_id))

        # Notify every resident who received the original invitation or
        # responded to the match. UNION removes people appearing in both sets.
        cursor.execute(
            """SELECT Resident_ID FROM Notifications WHERE Match_ID = %s
               UNION
               SELECT Resident_ID FROM Match_Responses WHERE Match_ID = %s""",
            (match_id, match_id),
        )
        recipient_ids = [
            row["Resident_ID"] for row in cursor.fetchall()
            if row["Resident_ID"] != resident["Resident_ID"]
        ]

        cursor.execute(
            "UPDATE Matches SET Match_Status = 'Cancelled' WHERE Match_ID = %s",
            (match_id,),
        )
        # Keep the linked booking row for history, but release its time slot.
        cursor.execute(
            "UPDATE Bookings SET Booking_Status = 'Cancelled' WHERE Match_ID = %s",
            (match_id,),
        )

        if recipient_ids:
            time_text = mysql_time_as_time(match["Start_Time"]).strftime("%I:%M %p").lstrip("0")
            message = (
                f"The {match['Sport']} match on {match['Match_Date'].strftime('%d %B')} "
                f"at {time_text} was cancelled by {resident['Resident_Name']}."
            )
            cursor.executemany(
                """INSERT INTO Notifications
                   (Notification_ID, Resident_ID, Match_ID, Title, Message)
                   VALUES (%s, %s, %s, %s, %s)""",
                [
                    (make_id("N", 14), recipient_id, match_id, "Match cancelled", message)
                    for recipient_id in recipient_ids
                ],
            )
        connection.commit()
        flash("Match cancelled. Its facility time has been released.", "success")
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor.close()
    return redirect(url_for("match_details", match_id=match_id))


@app.post("/matches/<match_id>/respond")
@login_required
def respond_to_match(match_id):
    response_value = request.form.get("response", "").upper()
    if response_value not in {"YES", "MAYBE", "NO"}:
        flash("Choose YES, MAYBE, or NO.", "error")
        return redirect(url_for("match_details", match_id=match_id))
    resident = g.current_resident
    connection = db_connection()
    cursor = connection.cursor(dictionary=True)
    try:
        connection.commit()
        connection.start_transaction()
        cursor.execute("SELECT * FROM Matches WHERE Match_ID = %s FOR UPDATE", (match_id,))
        match = cursor.fetchone()
        if not match:
            connection.rollback()
            abort(404)
        if match["Organizer_ID"] == resident["Resident_ID"]:
            connection.rollback()
            flash("The organizer is already listed as the match host.", "info")
            return redirect(url_for("match_details", match_id=match_id))
        if str(match["Match_Status"] or "").lower() in {"cancelled", "canceled", "completed"}:
            connection.rollback()
            flash("This match is closed to responses.", "error")
            return redirect(url_for("match_details", match_id=match_id))
        if match["Match_Date"] < date.today() or (
            match["Match_Date"] == date.today()
            and mysql_time_as_time(match["Start_Time"]) <= datetime.now().time()
        ):
            connection.rollback()
            flash("This match has already passed.", "error")
            return redirect(url_for("match_details", match_id=match_id))
        cursor.execute(
            """SELECT Response_ID, Response FROM Match_Responses
               WHERE Match_ID = %s AND Resident_ID = %s FOR UPDATE""",
            (match_id, resident["Resident_ID"]),
        )
        previous = cursor.fetchone()
        if response_value == "YES" and (not previous or str(previous["Response"]).upper() != "YES"):
            cursor.execute(
                """SELECT COUNT(DISTINCT Resident_ID) AS total FROM Match_Responses
                   WHERE Match_ID = %s AND UPPER(Response) = 'YES'""",
                (match_id,),
            )
            joined = cursor.fetchone()["total"]
            if joined >= int(match["Players_Required"]):
                connection.rollback()
                flash("This match has no open player spots left.", "error")
                return redirect(url_for("match_details", match_id=match_id))
        cursor.execute(
            """SELECT Skill_Level FROM Sports_Interest
               WHERE Resident_ID = %s AND Sport = %s ORDER BY Interest_ID LIMIT 1""",
            (resident["Resident_ID"], match["Sport"]),
        )
        skill_row = cursor.fetchone()
        skill_level = skill_row["Skill_Level"] if skill_row else None
        if previous:
            cursor.execute(
                """UPDATE Match_Responses SET Response = %s, Response_Time = NOW(), Skill_Level = %s
                   WHERE Response_ID = %s""",
                (response_value, skill_level, previous["Response_ID"]),
            )
        else:
            cursor.execute(
                """INSERT INTO Match_Responses
                   (Response_ID, Match_ID, Resident_ID, Response, Response_Time, Skill_Level)
                   VALUES (%s, %s, %s, %s, NOW(), %s)""",
                (make_id("R", 14), match_id, resident["Resident_ID"], response_value, skill_level),
            )
        connection.commit()
        flash("Your match response has been saved.", "success")
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor.close()
    return redirect(url_for("match_details", match_id=match_id))


@app.get("/notifications")
@login_required
def notifications():
    cursor = db_connection().cursor(dictionary=True)
    try:
        cursor.execute(
            """SELECT n.Notification_ID, n.Match_ID, n.Title, n.Message,
                      n.Is_Read, n.Created_At, m.Match_Date, m.Start_Time, m.Sport
               FROM Notifications AS n
               LEFT JOIN Matches AS m ON m.Match_ID = n.Match_ID
               WHERE n.Resident_ID = %s
               ORDER BY n.Is_Read, n.Created_At DESC""",
            (g.current_resident["Resident_ID"],),
        )
        rows = cursor.fetchall()
    finally:
        cursor.close()
    return render_template(
        "notifications.html",
        unread=[row for row in rows if not row["Is_Read"]],
        read=[row for row in rows if row["Is_Read"]],
    )


@app.post("/notifications/<notification_id>/read")
@login_required
def mark_notification_read(notification_id):
    cursor = db_connection().cursor()
    try:
        cursor.execute(
            """UPDATE Notifications SET Is_Read = TRUE
               WHERE Notification_ID = %s AND Resident_ID = %s""",
            (notification_id, g.current_resident["Resident_ID"]),
        )
        db_connection().commit()
    finally:
        cursor.close()
    return redirect(url_for("notifications"))


@app.route("/bookings", methods=["GET", "POST"])
@login_required
def bookings():
    resident = g.current_resident
    connection = db_connection()
    if request.method == "POST":
        sport = request.form.get("sport", "").strip()
        facility = request.form.get("facility", "").strip()
        date_raw = request.form.get("booking_date", "").strip()
        time_raw = request.form.get("start_time", "").strip()
        try:
            booking_date = date.fromisoformat(date_raw)
            start_time = datetime.strptime(time_raw, "%H:%M").time()
            duration = Decimal(request.form.get("duration", ""))
            if booking_date < date.today() or (
                booking_date == date.today()
                and datetime.combine(booking_date, start_time) <= datetime.now()
            ):
                raise ValueError("Choose a future date and time.")
            if duration < Decimal("0.25") or duration > Decimal("12"):
                raise ValueError("Duration must be between 0.25 and 12 hours.")
        except (ValueError, InvalidOperation, TypeError) as exc:
            flash(str(exc) or "Enter a valid booking date, time, and duration.", "error")
            return redirect(url_for("bookings"))

        cursor = connection.cursor()
        try:
            connection.commit()
            connection.start_transaction()
            cursor.execute("SELECT 1 FROM Sports WHERE Sport = %s", (sport,))
            if not cursor.fetchone():
                connection.rollback()
                flash("Choose a sport from the JoyQuest sports list.", "error")
                return redirect(url_for("bookings"))
            if not facility_is_available(connection, facility, booking_date, start_time, duration):
                connection.rollback()
                flash("That facility is already booked for an overlapping time.", "error")
                return redirect(url_for("bookings"))
            cursor.execute(
                """INSERT INTO Bookings
                   (Booking_ID, Match_ID, Organizer_ID, Facility, Sport, Booking_Date,
                    Start_Time, Duration_Hours, Total_Amount, Booking_Status)
                   VALUES (%s, NULL, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    make_id("B", 14), resident["Resident_ID"], facility, sport,
                    booking_date, start_time, duration, Decimal("0.00"), "Confirmed",
                ),
            )
            connection.commit()
            flash("Your facility booking has been confirmed.", "success")
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor.close()
        return redirect(url_for("bookings"))

    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute(
            """SELECT Booking_ID, Match_ID, Facility, Sport, Booking_Date,
                      Start_Time, Duration_Hours, Total_Amount, Booking_Status
               FROM Bookings WHERE Organizer_ID = %s
               ORDER BY Booking_Date DESC, Start_Time DESC""",
            (resident["Resident_ID"],),
        )
        my_bookings = cursor.fetchall()
        cursor.execute("SELECT Facility_Name, Facility_Type, Capacity FROM Facilities ORDER BY Facility_Name")
        facilities = cursor.fetchall()
        cursor.execute("SELECT Sport FROM Sports ORDER BY Sport")
        sport_options = [row["Sport"] for row in cursor.fetchall()]
    finally:
        cursor.close()
    return render_template(
        "bookings.html", bookings=my_bookings, facilities=facilities,
        sports=sport_options,
    )


def get_resident_matches(connection, resident_id):
    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute(
            """SELECT DISTINCT m.Match_ID, m.Organizer_ID, m.Sport, m.Match_Date,
                      m.Start_Time, m.Duration_Hours, m.Players_Required, m.Entry_Fee,
                      m.Facility, m.Match_Status, m.Tower_ID,
                      r.Resident_Name AS Organizer_Name,
                      EXISTS(SELECT 1 FROM Match_Responses AS own_response
                             WHERE own_response.Match_ID = m.Match_ID
                               AND own_response.Resident_ID = %s
                               AND UPPER(own_response.Response) = 'YES') AS Is_Joined
               FROM Matches AS m
               LEFT JOIN Residents AS r ON r.Resident_ID = m.Organizer_ID
               LEFT JOIN Match_Responses AS mr ON mr.Match_ID = m.Match_ID
               WHERE m.Organizer_ID = %s OR (mr.Resident_ID = %s AND UPPER(mr.Response) = 'YES')
               ORDER BY m.Match_Date DESC, m.Start_Time DESC""",
            (resident_id, resident_id, resident_id),
        )
        return cursor.fetchall()
    finally:
        cursor.close()


@app.get("/my-matches")
@login_required
def my_matches():
    rows = get_resident_matches(db_connection(), g.current_resident["Resident_ID"])
    created = [row for row in rows if row["Organizer_ID"] == g.current_resident["Resident_ID"]]
    joined = [
        row for row in rows
        if row["Organizer_ID"] != g.current_resident["Resident_ID"] and row["Is_Joined"]
    ]
    upcoming = [
        row for row in rows
        if (
            row["Match_Date"] > date.today()
            or (
                row["Match_Date"] == date.today()
                and mysql_time_as_time(row["Start_Time"]) > datetime.now().time()
            )
        )
        and str(row["Match_Status"] or "").lower() not in {"cancelled", "canceled", "completed"}
    ]
    completed = [
        row for row in rows
        if str(row["Match_Status"] or "").lower() == "completed"
    ]
    cancelled = [
        row for row in rows
        if str(row["Match_Status"] or "").lower() in {"cancelled", "canceled"}
    ]
    return render_template(
        "my_matches.html", created=created, joined=joined,
        upcoming=upcoming, completed=completed, cancelled=cancelled,
    )


@app.route("/feedback/<match_id>", methods=["GET", "POST"])
@login_required
def feedback(match_id):
    resident_id = g.current_resident["Resident_ID"]
    cursor = db_connection().cursor(dictionary=True)
    try:
        cursor.execute("SELECT Match_ID, Sport, Match_Date, Match_Status FROM Matches WHERE Match_ID = %s", (match_id,))
        match = cursor.fetchone()
        if not match:
            abort(404)
        cursor.execute(
            """SELECT 1 FROM Matches AS m WHERE m.Match_ID = %s AND (
                   m.Organizer_ID = %s OR EXISTS (
                       SELECT 1 FROM Match_Responses AS mr
                       WHERE mr.Match_ID = m.Match_ID AND mr.Resident_ID = %s
                         AND UPPER(mr.Response) = 'YES'
                   ))""",
            (match_id, resident_id, resident_id),
        )
        if not cursor.fetchone():
            abort(403)
        cursor.execute(
            "SELECT Feedback_ID, Rating, Experience FROM Feedback WHERE Match_ID = %s AND Resident_ID = %s",
            (match_id, resident_id),
        )
        existing = cursor.fetchone()
    finally:
        cursor.close()

    if request.method == "POST":
        if str(match["Match_Status"] or "").lower() != "completed":
            flash("Feedback is available after the match is marked completed.", "error")
            return redirect(url_for("my_matches"))
        try:
            rating = int(request.form.get("rating", ""))
        except ValueError:
            rating = 0
        experience = request.form.get("experience", "").strip().title()
        if rating not in {1, 2, 3, 4, 5} or experience not in {"Excellent", "Good", "Average", "Poor"}:
            flash("Choose a rating from 1 to 5 and an experience level.", "error")
            return render_template("feedback.html", match=match, existing=existing)
        connection = db_connection()
        cursor = connection.cursor(dictionary=True)
        try:
            connection.commit()
            connection.start_transaction()
            cursor.execute("SELECT Match_Status FROM Matches WHERE Match_ID = %s FOR UPDATE", (match_id,))
            locked_match = cursor.fetchone()
            if not locked_match or str(locked_match["Match_Status"] or "").lower() != "completed":
                connection.rollback()
                flash("Feedback is available after the match is marked completed.", "error")
                return redirect(url_for("my_matches"))
            cursor.execute(
                "SELECT Feedback_ID FROM Feedback WHERE Match_ID = %s AND Resident_ID = %s FOR UPDATE",
                (match_id, resident_id),
            )
            if cursor.fetchone():
                connection.rollback()
                flash("You have already submitted feedback for this match.", "info")
                return redirect(url_for("my_matches"))
            cursor.execute(
                """INSERT INTO Feedback (Feedback_ID, Match_ID, Resident_ID, Rating, Experience)
                   VALUES (%s, %s, %s, %s, %s)""",
                (make_id("F", 14), match_id, resident_id, rating, experience),
            )
            connection.commit()
            flash("Thanks for sharing your feedback.", "success")
            return redirect(url_for("my_matches"))
        except mysql.connector.IntegrityError:
            connection.rollback()
            flash("Feedback for this match has already been recorded.", "info")
            return redirect(url_for("my_matches"))
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor.close()
    return render_template("feedback.html", match=match, existing=existing)


if __name__ == "__main__":
    # Debug/reloader stays off by default so normal error pages never expose traces.
    app.run(
        host="127.0.0.1",
        port=int(__import__("os").getenv("PORT", "5000")),
        debug=False,
    )
