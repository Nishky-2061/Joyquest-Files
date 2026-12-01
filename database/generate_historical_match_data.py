"""Safely preview or insert a reproducible historical JoyQuest demo dataset.

Default behavior is read-only preview. Inserts require --execute and an exact
interactive confirmation. This script only INSERTs rows; it never updates or
deletes existing data and does not change the database schema.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
from pathlib import Path
import random
import sys

import mysql.connector


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config import Config  # noqa: E402  (loads the project's .env settings)


HISTORICAL_START = date(2026, 1, 1)
HISTORICAL_END = date(2026, 9, 30)
DEFAULT_COUNT = 2250
DEFAULT_SEED = 20261003
MIN_COUNT = 2000
MAX_COUNT = 2500
MAX_ENTRY_FEE = Decimal("99999999.99")
TABLE_COLUMNS = {
    "Matches": "Match_ID",
    "Match_Responses": "Response_ID",
    "Bookings": "Booking_ID",
    "Feedback": "Feedback_ID",
}


def parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Preview a reproducible historical match dataset. By default this "
            "script performs read-only queries; inserts require --execute."
        )
    )
    parser.add_argument(
        "--count", type=int, default=DEFAULT_COUNT,
        help=f"New historical matches to plan ({MIN_COUNT}-{MAX_COUNT}; default {DEFAULT_COUNT}).",
    )
    parser.add_argument(
        "--seed", type=int, default=DEFAULT_SEED,
        help=f"Fixed random seed for reproducibility (default {DEFAULT_SEED}).",
    )
    parser.add_argument(
        "--execute", action="store_true",
        help="After printing the plan, ask for exact confirmation and insert the rows.",
    )
    return parser.parse_args()


def connect_to_joyquest():
    if str(Config.MYSQL_DATABASE).lower() != "joyquest":
        raise RuntimeError("Configure MYSQL_DATABASE=joyquest in the existing .env file.")
    return mysql.connector.connect(
        host=Config.MYSQL_HOST,
        port=Config.MYSQL_PORT,
        user=Config.MYSQL_USER,
        password=Config.MYSQL_PASSWORD,
        database=Config.MYSQL_DATABASE,
        connection_timeout=10,
        autocommit=False,
    )


def require_compatible_schema(cursor):
    cursor.execute(
        """SELECT TABLE_NAME, ENGINE
           FROM INFORMATION_SCHEMA.TABLES
           WHERE TABLE_SCHEMA = DATABASE()
             AND TABLE_NAME IN (
                 'Residents', 'Towers', 'Sports', 'Sports_Interest', 'Facilities',
                 'Matches', 'Match_Responses', 'Bookings', 'Feedback'
             )"""
    )
    engines = {row["TABLE_NAME"].lower(): (row["ENGINE"] or "").lower() for row in cursor.fetchall()}
    required_tables = {
        "residents", "towers", "sports", "sports_interest", "facilities",
        "matches", "match_responses", "bookings", "feedback",
    }
    if required_tables - set(engines):
        raise RuntimeError("The existing JoyQuest database is missing one or more source tables.")
    if any(engines[name] != "innodb" for name in required_tables):
        raise RuntimeError("All source and destination tables must use InnoDB for transaction rollback safety.")

    required_columns = {
        "Residents": {"Resident_ID", "Tower_ID", "Society"},
        "Towers": {"Tower_ID", "Society"},
        "Sports": {"Sport"},
        "Sports_Interest": {"Resident_ID", "Sport", "Skill_Level"},
        "Facilities": {"Facility_Name"},
        "Matches": {
            "Match_ID", "Organizer_ID", "Society", "Tower_ID", "Sport", "Match_Date",
            "Start_Time", "Duration_Hours", "Players_Required", "Entry_Fee", "Facility", "Match_Status",
        },
        "Match_Responses": {"Response_ID", "Match_ID", "Resident_ID", "Response", "Response_Time", "Skill_Level"},
        "Bookings": {
            "Booking_ID", "Match_ID", "Organizer_ID", "Facility", "Sport", "Booking_Date",
            "Start_Time", "Duration_Hours", "Total_Amount", "Booking_Status",
        },
        "Feedback": {"Feedback_ID", "Match_ID", "Resident_ID", "Rating", "Experience"},
    }
    cursor.execute(
        """SELECT TABLE_NAME, COLUMN_NAME
           FROM INFORMATION_SCHEMA.COLUMNS
           WHERE TABLE_SCHEMA = DATABASE()
             AND TABLE_NAME IN (
                 'Residents', 'Towers', 'Sports', 'Sports_Interest', 'Facilities',
                 'Matches', 'Match_Responses', 'Bookings', 'Feedback'
             )"""
    )
    actual_columns = defaultdict(set)
    for row in cursor.fetchall():
        actual_columns[row["TABLE_NAME"].lower()].add(row["COLUMN_NAME"])
    for table, columns in required_columns.items():
        if columns - actual_columns.get(table.lower(), set()):
            raise RuntimeError(f"The existing {table} schema does not match the JoyQuest application columns.")


def as_time(value):
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)
    if isinstance(value, timedelta):
        seconds = int(value.total_seconds()) % (24 * 60 * 60)
        return time(seconds // 3600, (seconds % 3600) // 60)
    return datetime.strptime(str(value)[:8], "%H:%M:%S").time()


def as_decimal(value, default=None):
    if value is None:
        return default
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return default


def duration_minutes(duration_hours):
    return int(Decimal(str(duration_hours)) * Decimal(60))


def add_busy_interval(busy, facility, event_date, start_time, duration_hours):
    if not facility or event_date is None or start_time is None or duration_hours is None:
        return
    try:
        start = datetime.combine(event_date, as_time(start_time))
        end = start + timedelta(minutes=duration_minutes(duration_hours))
    except (TypeError, ValueError, InvalidOperation, OverflowError):
        return
    if end <= start:
        return
    day = start.date()
    while day <= end.date():
        busy[(facility, day)].append((start, end))
        day += timedelta(days=1)


def slot_is_free(busy, facility, slot_start, slot_end):
    return not any(
        slot_start < existing_end and existing_start < slot_end
        for existing_start, existing_end in busy.get((facility, slot_start.date()), ())
    )


def read_existing_schedule(cursor, *, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    cursor.execute(
        """SELECT Facility, Booking_Date, Start_Time, Duration_Hours
           FROM Bookings ORDER BY Facility, Booking_Date, Start_Time""" + suffix
    )
    bookings = cursor.fetchall()
    cursor.execute(
        """SELECT Facility, Match_Date, Start_Time, Duration_Hours
           FROM Matches ORDER BY Facility, Match_Date, Start_Time""" + suffix
    )
    matches = cursor.fetchall()
    return bookings, matches


def schedule_index(bookings, matches):
    busy = defaultdict(list)
    for row in bookings:
        add_busy_interval(busy, row["Facility"], row["Booking_Date"], row["Start_Time"], row["Duration_Hours"])
    for row in matches:
        add_busy_interval(busy, row["Facility"], row["Match_Date"], row["Start_Time"], row["Duration_Hours"])
    return busy


def stable_id(prefix, hex_length, seed, record_type, *parts):
    source = "|".join(["joyquest-historical-v1", str(seed), record_type, *(str(part) for part in parts)])
    return prefix + hashlib.sha256(source.encode("utf-8")).hexdigest()[:hex_length]


def weighted_choice(rng, values, weights):
    return rng.choices(values, weights=weights, k=1)[0]


def build_plan(cursor, count, seed):
    cursor.execute("SELECT Resident_ID, Tower_ID, Society FROM Residents ORDER BY Resident_ID")
    resident_rows = cursor.fetchall()
    cursor.execute("SELECT Tower_ID, Society FROM Towers ORDER BY Tower_ID")
    tower_rows = cursor.fetchall()
    cursor.execute("SELECT Sport FROM Sports ORDER BY Sport")
    sport_names = [row["Sport"] for row in cursor.fetchall()]
    cursor.execute("SELECT Facility_Name FROM Facilities ORDER BY Facility_Name")
    facility_names = [row["Facility_Name"] for row in cursor.fetchall()]
    cursor.execute(
        """SELECT Resident_ID, Sport, Skill_Level
           FROM Sports_Interest ORDER BY Interest_ID"""
    )
    interest_rows = cursor.fetchall()

    cursor.execute(
        """SELECT Match_ID, Sport, Players_Required, Entry_Fee, Facility,
                  Match_Date, Start_Time, Duration_Hours, Match_Status
           FROM Matches ORDER BY Match_ID"""
    )
    existing_matches = cursor.fetchall()
    cursor.execute(
        """SELECT Booking_ID, Facility, Booking_Date, Start_Time, Duration_Hours
           FROM Bookings ORDER BY Booking_ID"""
    )
    existing_bookings = cursor.fetchall()
    cursor.execute("SELECT Response_ID FROM Match_Responses ORDER BY Response_ID")
    existing_response_ids = {row["Response_ID"] for row in cursor.fetchall()}
    cursor.execute("SELECT Feedback_ID FROM Feedback ORDER BY Feedback_ID")
    existing_feedback_ids = {row["Feedback_ID"] for row in cursor.fetchall()}
    cursor.execute(
        """SELECT Experience, COUNT(*) AS Value_Count
           FROM Feedback
           WHERE Experience IS NOT NULL AND TRIM(Experience) <> ''
           GROUP BY Experience ORDER BY Experience"""
    )
    experience_rows = cursor.fetchall()
    cursor.execute(
        """SELECT Rating, COUNT(*) AS Value_Count
           FROM Feedback WHERE Rating BETWEEN 1 AND 5
           GROUP BY Rating ORDER BY Rating"""
    )
    rating_rows = cursor.fetchall()

    if not resident_rows or not tower_rows or not sport_names or not facility_names:
        raise RuntimeError("Residents, towers, sports, and facilities must all contain existing source data.")

    towers = {row["Tower_ID"]: row for row in tower_rows}
    residents_by_tower = defaultdict(list)
    for row in resident_rows:
        if row["Tower_ID"] in towers:
            residents_by_tower[row["Tower_ID"]].append(row)
    eligible_towers = sorted(tower_id for tower_id, rows in residents_by_tower.items() if rows)
    if not eligible_towers:
        raise RuntimeError("No existing residents are associated with a valid tower.")
    eligible_residents = [row for tower_id in eligible_towers for row in residents_by_tower[tower_id]]
    residents_by_id = {row["Resident_ID"]: row for row in eligible_residents}
    valid_sports = set(sport_names)
    valid_facilities = set(facility_names)

    skills = {}
    interested_residents = defaultdict(set)
    for row in interest_rows:
        if row["Resident_ID"] in residents_by_id and row["Sport"] in valid_sports:
            interested_residents[row["Sport"]].add(row["Resident_ID"])
            skills.setdefault((row["Resident_ID"], row["Sport"]), row["Skill_Level"])

    profiles_by_sport = defaultdict(list)
    matches_by_sport = Counter()
    matches_by_facility = Counter()
    facilities_by_sport = defaultdict(Counter)
    for row in existing_matches:
        sport = row["Sport"]
        status = str(row["Match_Status"] or "").strip().lower()
        if sport in valid_sports and status not in {"cancelled", "canceled"}:
            matches_by_sport[sport] += 1
            if row["Facility"] in valid_facilities:
                facilities_by_sport[sport][row["Facility"]] += 1
                matches_by_facility[row["Facility"]] += 1
            players = row["Players_Required"]
            duration = as_decimal(row["Duration_Hours"])
            fee = as_decimal(row["Entry_Fee"], Decimal("0.00"))
            if players is not None and duration is not None and fee is not None:
                players = int(players)
                if 1 <= players <= 100 and Decimal("0.25") <= duration <= Decimal("12") and Decimal("0") <= fee <= MAX_ENTRY_FEE:
                    profiles_by_sport[sport].append({
                        "players": players,
                        "duration": duration.quantize(Decimal("0.01")),
                        "fee": fee.quantize(Decimal("0.01")),
                    })

    bookings_by_facility = Counter(
        row["Facility"] for row in existing_bookings if row["Facility"] in valid_facilities
    )
    facility_weights = {
        facility: 1 + bookings_by_facility[facility] + matches_by_facility[facility]
        for facility in facility_names
    }
    sport_weights = {
        sport: max(1, len(interested_residents[sport]) + 2 * matches_by_sport[sport])
        for sport in sport_names
    }
    tower_weights = {
        tower_id: len(residents_by_tower[tower_id]) for tower_id in eligible_towers
    }
    experiences = [row["Experience"] for row in experience_rows]
    experience_weights = [int(row["Value_Count"]) for row in experience_rows]
    if not experiences:
        experiences = ["Excellent", "Good", "Average", "Poor"]
        experience_weights = [24, 40, 28, 8]
    rating_weights_by_value = {int(row["Rating"]): int(row["Value_Count"]) for row in rating_rows}
    # Small floors allow the historical sample to cover the full 1–5 rating scale.
    rating_values = [1, 2, 3, 4, 5]
    rating_weights = [max(2, rating_weights_by_value.get(value, 0)) for value in rating_values]

    existing_id_sets = {
        "Matches": {row["Match_ID"] for row in existing_matches},
        "Match_Responses": existing_response_ids,
        "Bookings": {row["Booking_ID"] for row in existing_bookings},
        "Feedback": existing_feedback_ids,
    }
    existing_response_pairs = set()
    cursor.execute("SELECT Match_ID, Resident_ID FROM Match_Responses")
    existing_response_pairs.update((row["Match_ID"], row["Resident_ID"]) for row in cursor.fetchall())
    existing_feedback_pairs = set()
    cursor.execute("SELECT Match_ID, Resident_ID FROM Feedback")
    existing_feedback_pairs.update((row["Match_ID"], row["Resident_ID"]) for row in cursor.fetchall())

    busy = schedule_index(*read_existing_schedule(cursor))
    rng = random.Random(seed)
    status_counts = {
        "Completed": (count * 80) // 100,
        "Cancelled": (count * 10) // 100,
    }
    status_counts["Full"] = count - status_counts["Completed"] - status_counts["Cancelled"]
    statuses = [status for status, amount in status_counts.items() for _ in range(amount)]
    rng.shuffle(statuses)
    historical_days = [
        HISTORICAL_START + timedelta(days=offset)
        for offset in range((HISTORICAL_END - HISTORICAL_START).days + 1)
    ]

    plan = {"matches": [], "responses": [], "bookings": [], "feedback": []}
    all_response_pairs = set()
    all_feedback_pairs = set()
    for index, status in enumerate(statuses, start=1):
        sport = weighted_choice(rng, sport_names, [sport_weights[value] for value in sport_names])
        tower_id = weighted_choice(rng, eligible_towers, [tower_weights[value] for value in eligible_towers])
        organizer = rng.choice(residents_by_tower[tower_id])
        profile_pool = profiles_by_sport.get(sport) or [
            {"players": 6, "duration": Decimal("1.50"), "fee": Decimal("100.00")}
        ]
        profile = rng.choice(profile_pool)
        players_required = profile["players"]
        duration = profile["duration"]
        entry_fee = Decimal("0.00") if status == "Cancelled" else profile["fee"]

        preferred_facilities = facilities_by_sport.get(sport)
        if preferred_facilities:
            venue_names = sorted(preferred_facilities)
            venue_weights = [preferred_facilities[name] for name in venue_names]
        else:
            venue_names = facility_names
            venue_weights = [facility_weights[name] for name in venue_names]

        duration_mins = duration_minutes(duration)
        start_minutes = [
            minute for minute in range(6 * 60, 22 * 60 + 1, 30)
            if minute + duration_mins <= 23 * 60
        ]
        if not start_minutes:
            raise RuntimeError(f"No valid same-day start time for the existing {sport} duration profile.")
        chosen = None
        for _attempt in range(1500):
            match_date = rng.choice(historical_days)
            facility = weighted_choice(rng, venue_names, venue_weights)
            minute = rng.choice(start_minutes)
            start_time = time(minute // 60, minute % 60)
            slot_start = datetime.combine(match_date, start_time)
            slot_end = slot_start + timedelta(minutes=duration_mins)
            if slot_is_free(busy, facility, slot_start, slot_end):
                chosen = (match_date, facility, start_time, slot_start, slot_end)
                break
        if not chosen:
            raise RuntimeError("Could not schedule the complete dataset without facility/time overlaps.")
        match_date, facility, start_time, slot_start, slot_end = chosen
        add_busy_interval(busy, facility, match_date, start_time, duration)

        match_id = stable_id("M", 9, seed, "match", index)
        match = {
            "Match_ID": match_id,
            "Organizer_ID": organizer["Resident_ID"],
            "Society": towers[tower_id]["Society"],
            "Tower_ID": tower_id,
            "Sport": sport,
            "Match_Date": match_date,
            "Start_Time": start_time,
            "Duration_Hours": duration,
            "Players_Required": players_required,
            "Entry_Fee": entry_fee,
            "Facility": facility,
            "Match_Status": status,
        }
        plan["matches"].append(match)

        if status == "Full":
            yes_count = players_required
        elif status == "Completed":
            yes_count = min(players_required, max(1, round(players_required * rng.uniform(0.55, 0.95))))
        else:
            yes_count = rng.randint(1, players_required)
        response_share = rng.uniform(0.56, 0.64)
        total_responses = max(yes_count, int(Decimal(yes_count / response_share).to_integral_value(rounding="ROUND_CEILING")))
        maybe_count = min(total_responses - yes_count, round(total_responses * rng.uniform(0.10, 0.15)))
        no_count = total_responses - yes_count - maybe_count
        other_residents = [row for row in eligible_residents if row["Resident_ID"] != organizer["Resident_ID"]]
        if total_responses - 1 > len(other_residents):
            raise RuntimeError("There are not enough distinct residents to form the generated responses.")
        invitees = rng.sample(other_residents, total_responses - 1)
        response_people = (
            [(organizer, "YES")]
            + [(row, "YES") for row in invitees[:yes_count - 1]]
            + [(row, "MAYBE") for row in invitees[yes_count - 1:yes_count - 1 + maybe_count]]
            + [(row, "NO") for row in invitees[yes_count - 1 + maybe_count:]]
        )
        if sum(response == "YES" for _, response in response_people) > players_required:
            raise AssertionError("Generated YES players exceed Players_Required.")
        yes_residents = []
        for person, response in response_people:
            resident_id = person["Resident_ID"]
            pair = (match_id, resident_id)
            if pair in all_response_pairs or pair in existing_response_pairs:
                raise AssertionError("Duplicate Match_ID + Resident_ID response pair planned.")
            all_response_pairs.add(pair)
            if response == "YES":
                yes_residents.append(resident_id)
            response_time = slot_start - timedelta(
                days=rng.randint(0, 25), minutes=rng.randint(0, 1439)
            )
            plan["responses"].append((
                stable_id("R", 14, seed, "response", match_id, resident_id),
                match_id,
                resident_id,
                response,
                response_time,
                skills.get((resident_id, sport)),
            ))

        if status != "Cancelled":
            plan["bookings"].append((
                stable_id("B", 14, seed, "booking", match_id),
                match_id,
                organizer["Resident_ID"],
                facility,
                sport,
                match_date,
                start_time,
                duration,
                Decimal("0.00"),
                "Completed",
            ))

        if status == "Completed":
            feedback_count = max(1, round(len(yes_residents) * rng.uniform(0.25, 0.40)))
            for resident_id in rng.sample(yes_residents, feedback_count):
                pair = (match_id, resident_id)
                if pair in all_feedback_pairs or pair in existing_feedback_pairs:
                    raise AssertionError("Duplicate Match_ID + Resident_ID feedback pair planned.")
                all_feedback_pairs.add(pair)
                rating = weighted_choice(rng, rating_values, rating_weights)
                if rating >= 5:
                    preferred = {"Excellent", "Good"}
                elif rating == 4:
                    preferred = {"Good", "Excellent", "Average"}
                elif rating == 3:
                    preferred = {"Average", "Good", "Needs Improvement"}
                else:
                    preferred = {"Needs Improvement", "Poor", "Average"}
                candidate_experiences = [i for i, value in enumerate(experiences) if value in preferred]
                if candidate_experiences:
                    values = [experiences[i] for i in candidate_experiences]
                    weights = [experience_weights[i] for i in candidate_experiences]
                else:
                    values, weights = experiences, experience_weights
                experience = weighted_choice(rng, values, weights)
                plan["feedback"].append((
                    stable_id("F", 14, seed, "feedback", match_id, resident_id),
                    match_id,
                    resident_id,
                    rating,
                    experience,
                ))

    check_primary_key_collisions(plan, existing_id_sets)
    plan["status_counts"] = status_counts
    plan["response_counts"] = Counter(row[3] for row in plan["responses"])
    plan["monthly_counts"] = Counter(row["Match_Date"].strftime("%Y-%m") for row in plan["matches"])
    plan["booking_facility_counts"] = Counter(row[3] for row in plan["bookings"])
    plan["source_counts"] = {
        "Residents": len(resident_rows),
        "Towers": len(tower_rows),
        "Sports": len(sport_names),
        "Facilities": len(facility_names),
        "Matches": len(existing_matches),
        "Match_Responses": len(existing_response_ids),
        "Bookings": len(existing_bookings),
        "Feedback": len(existing_feedback_ids),
    }
    plan["id_sets"] = existing_id_sets
    return plan


def check_primary_key_collisions(plan, existing_id_sets):
    proposed_ids = {
        "Matches": [row["Match_ID"] for row in plan["matches"]],
        "Match_Responses": [row[0] for row in plan["responses"]],
        "Bookings": [row[0] for row in plan["bookings"]],
        "Feedback": [row[0] for row in plan["feedback"]],
    }
    for table, ids in proposed_ids.items():
        if len(ids) != len(set(ids)) or set(ids) & existing_id_sets[table]:
            raise RuntimeError(
                f"Generated {table} IDs already exist or collide internally. "
                "No data was changed. Use a reviewed, different --seed only for a separate batch."
            )
    plan["proposed_ids"] = proposed_ids


def print_plan(plan, count, seed, *, execute_requested=False):
    print("\nJoyQuest historical match data plan")
    if execute_requested:
        print("Mode: INSERTION REQUESTED (nothing is written until the confirmation prompt is accepted)")
    else:
        print("Mode: DRY RUN (read-only; no rows will be written)")
    print(f"Database: {Config.MYSQL_DATABASE}")
    print(f"Fixed seed: {seed}")
    print(f"Historical dates: {HISTORICAL_START.isoformat()} through {HISTORICAL_END.isoformat()} (no future dates)")
    print(f"New Matches: {count}")
    print("Match status counts:")
    for status in ("Completed", "Cancelled", "Full"):
        print(f"  {status}: {plan['status_counts'][status]}")
    print("New Match_Responses:")
    total_responses = len(plan["responses"])
    for response in ("YES", "MAYBE", "NO"):
        amount = plan["response_counts"][response]
        share = (amount / total_responses * 100) if total_responses else 0
        print(f"  {response}: {amount} ({share:.1f}%)")
    print(f"New Bookings: {len(plan['bookings'])} (non-cancelled matches only; status Completed)")
    print(f"New Feedback rows: {len(plan['feedback'])} (completed matches and YES participants only)")
    print("Bookings by facility:")
    for facility, amount in sorted(plan["booking_facility_counts"].items()):
        print(f"  {facility}: {amount}")
    print("Planned matches by month:")
    for month in sorted(plan["monthly_counts"]):
        print(f"  {month}: {plan['monthly_counts'][month]}")
    print("Current source row counts (read-only inspection):")
    for table in ("Towers", "Residents", "Sports", "Facilities", "Matches", "Match_Responses", "Bookings", "Feedback"):
        print(f"  {table}: {plan['source_counts'][table]}")
    print("Existing data action: no UPDATE, DELETE, TRUNCATE, or schema changes; only new rows are planned.")


def find_id_collisions(cursor, proposed_ids):
    collisions = {}
    for table, column in TABLE_COLUMNS.items():
        found = set()
        ids = proposed_ids[table]
        for offset in range(0, len(ids), 400):
            batch = ids[offset:offset + 400]
            if not batch:
                continue
            placeholders = ", ".join(["%s"] * len(batch))
            cursor.execute(
                f"SELECT {column} FROM {table} WHERE {column} IN ({placeholders}) FOR UPDATE",
                tuple(batch),
            )
            found.update(row[column] for row in cursor.fetchall())
        if found:
            collisions[table] = found
    return collisions


def validate_fresh_schedule(cursor, plan):
    cursor.execute("SELECT Facility_Name FROM Facilities ORDER BY Facility_ID FOR UPDATE")
    current_facilities = {row["Facility_Name"] for row in cursor.fetchall()}
    planned_facilities = {row["Facility"] for row in plan["matches"]}
    if not planned_facilities <= current_facilities:
        raise RuntimeError("Facilities changed since planning; no rows were inserted. Run a fresh preview.")
    busy = schedule_index(*read_existing_schedule(cursor, lock=True))
    for match in plan["matches"]:
        start = datetime.combine(match["Match_Date"], match["Start_Time"])
        end = start + timedelta(minutes=duration_minutes(match["Duration_Hours"]))
        if not slot_is_free(busy, match["Facility"], start, end):
            raise RuntimeError("A facility time became occupied since planning; no rows were inserted. Run a fresh preview.")
        add_busy_interval(busy, match["Facility"], match["Match_Date"], match["Start_Time"], match["Duration_Hours"])


def insert_plan(connection, cursor, plan):
    connection.rollback()
    connection.start_transaction()
    # The app locks the chosen Facilities row before booking. Lock all facility
    # rows in a stable order, then re-check every slot against current data.
    cursor.execute("SELECT Facility_Name FROM Facilities ORDER BY Facility_ID FOR UPDATE")
    cursor.fetchall()
    validate_fresh_schedule(cursor, plan)
    collisions = find_id_collisions(cursor, plan["proposed_ids"])
    if collisions:
        names = ", ".join(sorted(collisions))
        raise RuntimeError(f"Generated key collision found in {names}; no rows were inserted.")

    cursor.executemany(
        """INSERT INTO Matches
           (Match_ID, Organizer_ID, Society, Tower_ID, Sport, Match_Date, Start_Time,
            Duration_Hours, Players_Required, Entry_Fee, Facility, Match_Status)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        [(
            row["Match_ID"], row["Organizer_ID"], row["Society"], row["Tower_ID"],
            row["Sport"], row["Match_Date"], row["Start_Time"], row["Duration_Hours"],
            row["Players_Required"], row["Entry_Fee"], row["Facility"], row["Match_Status"],
        ) for row in plan["matches"]],
    )
    cursor.executemany(
        """INSERT INTO Match_Responses
           (Response_ID, Match_ID, Resident_ID, Response, Response_Time, Skill_Level)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        plan["responses"],
    )
    cursor.executemany(
        """INSERT INTO Bookings
           (Booking_ID, Match_ID, Organizer_ID, Facility, Sport, Booking_Date,
            Start_Time, Duration_Hours, Total_Amount, Booking_Status)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        plan["bookings"],
    )
    cursor.executemany(
        """INSERT INTO Feedback (Feedback_ID, Match_ID, Resident_ID, Rating, Experience)
           VALUES (%s, %s, %s, %s, %s)""",
        plan["feedback"],
    )
    connection.commit()


def main():
    args = parse_args()
    if not MIN_COUNT <= args.count <= MAX_COUNT:
        print(f"Choose --count between {MIN_COUNT} and {MAX_COUNT}.")
        return 2
    if HISTORICAL_END >= date.today():
        print("Historical end date is not in the past; refusing to plan future matches.")
        return 2

    connection = None
    cursor = None
    try:
        connection = connect_to_joyquest()
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT DATABASE() AS Database_Name")
        active_database = cursor.fetchone()["Database_Name"]
        if str(active_database).lower() != "joyquest":
            raise RuntimeError("The connection did not select the existing joyquest database.")
        require_compatible_schema(cursor)
        plan = build_plan(cursor, args.count, args.seed)
        print_plan(plan, args.count, args.seed, execute_requested=args.execute)

        if not args.execute:
            connection.rollback()
            print("\nNo rows were written. Review this plan, then rerun with --execute to request confirmation.")
            return 0

        confirmation = input(
            f"\nThis will INSERT {args.count} matches and the related rows listed above. "
            f"Type INSERT {args.count} {args.seed} to continue: "
        ).strip()
        if confirmation != f"INSERT {args.count} {args.seed}":
            connection.rollback()
            print("Confirmation did not match. No rows were written.")
            return 0

        insert_plan(connection, cursor, plan)
        print("\nTransaction committed successfully.")
        print(f"Inserted Matches: {len(plan['matches'])}")
        print(f"Inserted Match_Responses: {len(plan['responses'])}")
        print(f"Inserted Bookings: {len(plan['bookings'])}")
        print(f"Inserted Feedback: {len(plan['feedback'])}")
        return 0
    except mysql.connector.Error as error:
        if connection is not None:
            connection.rollback()
        print(
            "MySQL operation failed; the transaction was rolled back. "
            f"Error type: {type(error).__name__}; code: {getattr(error, 'errno', 'unknown')}."
        )
        return 1
    except Exception as error:
        if connection is not None:
            connection.rollback()
        print(f"Stopped safely; the transaction was rolled back. {type(error).__name__}: {error}")
        return 1
    finally:
        if cursor is not None:
            cursor.close()
        if connection is not None:
            connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
