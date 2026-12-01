# JoyQuest Sports Community

Phase 3 is a responsive Flask web application for residents of the JoyQuest society. It connects directly to the existing MySQL `joyquest` database and keeps the current resident, sport, facility, match, booking, and feedback data intact.

## Technologies

- Frontend: HTML5, CSS3, and JavaScript
- Backend: Python 3 and Flask
- Database: MySQL 8.4.11 through `mysql-connector-python`
- Password security: Werkzeug password hashing
- Configuration: environment variables loaded from a local `.env` file

## Project structure

```text
JoyQuest/
├── app.py
├── config.py
├── requirements.txt
├── .env.example
├── .gitignore
├── README.md
├── database/
│   ├── database_auth.sql
│   ├── analytics_views.sql
│   └── generate_historical_match_data.py
├── templates/
│   ├── base.html
│   ├── index.html
│   ├── register.html
│   ├── login.html
│   ├── dashboard.html
│   ├── directory.html
│   ├── directory_tower.html
│   ├── directory_flat.html
│   ├── profile.html
│   ├── sports.html
│   ├── matches.html
│   ├── create_match.html
│   ├── match_details.html
│   ├── analytics.html
│   ├── notifications.html
│   ├── bookings.html
│   ├── my_matches.html
│   ├── feedback.html
│   └── error.html
└── static/
    ├── css/style.css
    ├── js/main.js
    ├── js/analytics.js
    └── images/
```

## MySQL setup

Use the already populated `joyquest` database. Do not create a replacement database or drop/rebuild any existing table.

On the first request that reaches MySQL, the app checks that:

1. The selected database is named `joyquest`.
2. The ten existing project tables are present: `Towers`, `Flats`, `Residents`, `Sports`, `Sports_Interest`, `Facilities`, `Matches`, `Match_Responses`, `Bookings`, and `Feedback`.
3. Only after those checks, it runs `CREATE TABLE IF NOT EXISTS` for `User_Accounts` and `Notifications`.

The app does not alter the existing project tables or seed data. If a support table already exists, the app checks its required columns and reports a setup error rather than modifying its structure. The matching manual SQL is in `database/database_auth.sql`; use that file only after selecting the existing `joyquest` database and confirming its `Residents` and `Matches` tables are present.

## Environment variables

Copy `.env.example` to `.env` in this project directory and edit the MySQL connection values. For example:

```dotenv
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=your_mysql_password
MYSQL_DATABASE=joyquest
FLASK_SECRET_KEY=replace_with_a_private_random_secret
SESSION_COOKIE_SECURE=false
```

The example leaves `MYSQL_PASSWORD` empty to match a local development server configured without a password. Replace it with the credential for your local MySQL account when needed. The password is read from `.env`, never from source code. `.env` is excluded by `.gitignore`.

For a session key, generate a random value in PowerShell:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

Copy that output into `FLASK_SECRET_KEY`. Set `SESSION_COOKIE_SECURE=true` when serving the app over HTTPS.

## Installation and running

From a PowerShell terminal in this `JoyQuest` directory:

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env with your local MySQL credentials and a private FLASK_SECRET_KEY.
python app.py
```

Open <http://127.0.0.1:5000>.

## Registration and login

1. Choose **Register** and enter a Resident ID already present in `Residents`.
2. The page checks the Resident ID against MySQL. Unknown IDs and IDs with an existing account are rejected.
3. Create a password with at least eight characters. The database stores only a Werkzeug password hash.
4. Log in with the Resident ID and password. The profile name, tower, flat, age, and gender are read from `Residents`.

For the requested R0387 walkthrough, register with Resident ID `R0387` and a password you choose locally. The expected resident name comes from the database record (`Nishant Nimbalkar`); it is not hard-coded. If an account for R0387 already exists, log in with the password previously chosen for that account. There is no seeded or default password.

## Features included

- Responsive JoyQuest home page and sports directory
- Resident ID registration, login, logout, sessions, and CSRF checks
- Resident dashboard and read-only MySQL profile
- Authenticated Society Directory flow: Tower → Flat → Residents → Sports Interests, all read live from the existing tables
- Sports interest create, update, and removal using the `Sports` table as its source
- Match discovery with sport, date, tower, organizer skill, and open-spots filters
- Match creation with resident-derived organizer/tower, unique IDs, facility availability checking, a linked booking, and the organizer added once as a YES player
- Organizer match completion after the scheduled end time, which closes its linked booking and enables feedback
- Organizer-only match cancellation that keeps match and booking history, releases the facility, and notifies invitation recipients and responders
- YES/MAYBE/NO player responses with updates instead of duplicate response rows and the resident's sport skill recorded
- Sport-interest notifications when a new match is created, with read/unread state
- Facility directory, live availability panel, and standalone booking form with matching overlap prevention and a final transactional availability check
- Public native Sports Analytics dashboard at `/analytics`, with seven tabbed categories and read-only aggregate API data
- Created, joined, upcoming, completed, and cancelled match sections
- Feedback for completed matches with a duplicate-submission guard
- Analytics SQL views for sports interest, match participation, facility utilization, and feedback

## Society Directory

Logged-in residents can open **Society Directory** from the navigation and browse:

`Society Directory → Tower → Flat → Residents → Sports Interests`

The tower page queries `Towers` and counts actual rows in `Flats` for each tower. A tower page filters `Flats` by `Tower_ID`; a flat page verifies that the selected `Flat_ID` belongs to that tower, then queries only residents in that exact flat. Its single grouped query left-joins `Sports_Interest` and aggregates distinct sports per resident, so multiple interests never duplicate a resident card. The directory shows resident name, ID, tower, flat number, and sports only; age, gender, and registration date are neither selected for nor rendered in this feature. Empty flats display “No residents registered in this flat.” No tower, flat, or resident rows are created or changed.

Routes: `/directory`, `/directory/tower/<tower_id>`, and `/directory/tower/<tower_id>/flat/<flat_id>`. All three require the existing resident login session. Breadcrumbs and back links follow the same database IDs used by the routes.

Facility rates are not represented in the existing `Facilities` columns. New facility bookings therefore store `Total_Amount = 0.00`; the app does not infer facility prices from match entry fees. A match created through the app also creates a linked booking so the selected facility is reserved. Bookings use the `Confirmed` status; cancelled/rejected rows already in the database do not block availability.

## Database tables used

The original normalized tables stay in place: `Towers`, `Flats`, `Residents`, `Sports`, `Sports_Interest`, `Facilities`, `Matches`, `Match_Responses`, `Bookings`, and `Feedback`. Phase 3 adds only `User_Accounts` and `Notifications` when missing. SQL is parameterized, resident and sports data is read from MySQL, and authentication fields are not stored in the `Residents` table.

## Test and connection checks

The app exposes a small connection check that does not return credentials or resident data:

```powershell
Invoke-RestMethod http://127.0.0.1:5000/health
```

Success returns `status: ok` and `database: joyquest`. An HTTP 503 means the app could not connect or the schema guard found a problem. The homepage remains available and shows a connection message when MySQL is unavailable.

Manual feature checks:

1. Open `/health` and confirm `joyquest` is selected.
2. Register Resident ID `R0387`; confirm the profile name reads from MySQL.
3. Register R0387 a second time and confirm duplicate registration is rejected.
4. Log in, open the dashboard, profile, and sports interests.
5. Save a sport interest, then update it and confirm the same interest row is reused.
6. Create a future match. Confirm a linked row is created in `Bookings` and only residents interested in that sport receive notifications.
7. Confirm the organizer appears once in the lineup as YES and counts toward `Players_Required`; join as another resident, change that response, and confirm the player count updates without duplicate rows.
8. On Facilities & bookings, enter a sport, future date, start time and duration. Confirm every facility receives an Available or Not available result, unavailable rows show their conflicting booking time, and only available facilities can be selected.
9. Try an overlapping booking; the availability panel should report Not available and a direct/stale form submission should still be rejected by the backend. A booking starting exactly when another ends should be available. A cancelled or rejected booking should not block that slot.
10. After a match’s scheduled end time, open its details as organizer, mark it completed, then submit feedback as a participant.
11. As a non-organizer, try to cancel a match and confirm access is denied.
12. As organizer, cancel an open match; confirm its status remains in `Matches` as `Cancelled`, its linked booking remains with `Booking_Status = 'Cancelled'`, and invitees/responders receive cancellation notifications.
13. Try to join or change a response after cancellation; confirm the response is rejected and the cancelled facility time can be booked again.
14. Log out and open a protected URL; it should redirect to login.

This workspace does not contain a known R0387 password. Create one through registration for a new account, or use the password already associated with an existing account.

## Analytics and Power BI

The website includes a public, aggregate-only dashboard at **`/analytics`**. It is linked from the shared navigation and organizes JoyQuest Overview, Sports Analytics, Tower & Resident Analysis, Match Analytics, Facility Utilization, Booking & Resource Insights, and Engagement & Feedback into seven responsive tabs. Each KPI/chart explains what it measures, why it matters, a live data-driven insight, and an action linking to an existing JoyQuest workflow. Selecting a sport filters the upcoming-match panel to real matches with open YES spots; responding and organizing still use the existing authenticated routes.

`GET /api/analytics` returns the read-only aggregate dataset used by Chart.js. `GET /api/analytics/upcoming?sport=<existing sport>` returns a small list of real future matches without resident identities. Resident-derived categories with fewer than five records are suppressed/grouped, feedback and match responses are not described as verified attendance, and no chart is built from `Bookings.Total_Amount`. The dashboard uses Chart.js 4.5.1 from jsDelivr; no Python dependency or database migration was added. A network connection to the CDN is needed for interactive charts; a useful loading/error message remains if the API or chart script is unavailable.

The views in `database/analytics_views.sql` are optional and use separate `vw_joyquest_*` names. First confirm the four names are unused in `INFORMATION_SCHEMA.VIEWS`, then run the script once against `joyquest`. The views expose resident interest counts, match response counts, cancellation/active flags, booking/facility fields, and feedback fields without denormalizing the base tables. Cancelled matches stay visible for Power BI, while `Is_Active_Upcoming` and `Counts_Toward_Utilization` exclude cancelled items from active counts. Power BI can connect read-only to `joyquest` and import the existing tables and/or those views.

Useful metrics can be calculated in Power BI from the normalized fields: resident counts, sports popularity, match status totals, players joined, match fill rate, facility hours, booking totals, rating averages, and notification read rate. `Notifications.Is_Read` provides a read state; a separate response-to-notification event is not captured by the current requested schema.

## Historical/demo match data generator

`database/generate_historical_match_data.py` can plan a reproducible batch of 2,000–2,500 historical matches (default 2,250) between 2026-01-01 and 2026-09-30. It reads valid residents, towers, sports, facilities, existing match profiles, and existing feedback values from the configured `joyquest` database. It weights sports, towers, and sport/facility pairings from existing data, includes the organizer as one YES player, avoids duplicate participant/feedback pairs and overlapping facility time slots, and creates no booking rows for cancelled matches. It uses only INSERT statements and does not create/alter tables or update/delete existing rows. All inserts run in one InnoDB transaction.

The script is deliberately review-first. Running it without flags is read-only and prints the planned status, response, booking, feedback, facility, and monthly counts. It does not insert rows. Review the dry-run output first:

```powershell
python database/generate_historical_match_data.py
```

Only after reviewing that plan, request insertion with:

```powershell
python database/generate_historical_match_data.py --execute
```

The execution request prints the plan again and waits for the exact confirmation `INSERT 2250 20261003` (or the count and seed you supplied). A mismatch cancels without writing. A fixed seed makes the plan reproducible for unchanged source data; generated primary-key collisions, including a rerun of the same batch, are rejected before insertion. If a write fails, the transaction rolls back. The script also locks/rechecks facility schedules immediately before inserts to prevent overlaps with bookings created after the preview. It does not send notifications.

Facility `Bookings.Total_Amount` remains ₹0.00, matching existing JoyQuest behavior because the schema has no facility tariff. The generator preserves `Matches.Entry_Fee` values from existing match profiles. The schema does not define whether that fee is per participant or track payments, so do not treat it as collected revenue without confirming that business rule; booking amounts are not facility fees.

After a reviewed and confirmed execution, use these read-only checks:

```sql
SELECT COUNT(*) AS Match_Count FROM Matches;
SELECT COUNT(*) AS Response_Count FROM Match_Responses;
SELECT COUNT(*) AS Booking_Count FROM Bookings;
SELECT COUNT(*) AS Feedback_Count FROM Feedback;

SELECT DATE_FORMAT(Match_Date, '%Y-%m') AS Match_Month,
       Match_Status,
       COUNT(*) AS Match_Count
FROM Matches
WHERE Match_Date BETWEEN '2026-01-01' AND '2026-09-30'
GROUP BY DATE_FORMAT(Match_Date, '%Y-%m'), Match_Status
ORDER BY Match_Month, Match_Status;

SELECT Match_Status, COUNT(*) AS Match_Count
FROM Matches
WHERE Match_Date BETWEEN '2026-01-01' AND '2026-09-30'
GROUP BY Match_Status
ORDER BY Match_Status;
```

## Troubleshooting

- **Connection refused:** confirm the MySQL service is running and `MYSQL_HOST`/`MYSQL_PORT` match it.
- **Access denied:** set the correct `MYSQL_USER` and `MYSQL_PASSWORD` in `.env`.
- **Wrong database:** set `MYSQL_DATABASE=joyquest`; the app refuses to use another selected database.
- **Missing tables:** verify that this is the existing project database and that all ten original tables are present. The app does not create a replacement database or original project tables.
- **Support table setup error:** inspect the app terminal output and confirm existing `User_Accounts` or `Notifications` tables have the expected columns. The app will not alter those tables.
- **R0387 already registered:** log in with its existing password; duplicate account creation is intentionally blocked.
- **Port in use:** stop the other local app or set a different `PORT` environment variable before running `python app.py`.
- **Passwords/sessions reset after restarting:** set a stable `FLASK_SECRET_KEY` in `.env`.
