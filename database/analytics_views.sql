-- Optional, Power BI-friendly views for the existing normalized schema.
-- Review database/README.md before running. Views use new JoyQuest-specific
-- names and do not alter any source tables.

CREATE VIEW vw_joyquest_sports_interest AS
SELECT
    s.Sport_ID,
    s.Sport,
    COUNT(DISTINCT si.Resident_ID) AS Interested_Residents,
    COUNT(si.Interest_ID) AS Interest_Records
FROM Sports AS s
LEFT JOIN Sports_Interest AS si ON si.Sport = s.Sport
GROUP BY s.Sport_ID, s.Sport;

CREATE VIEW vw_joyquest_match_summary AS
SELECT
    m.Match_ID,
    m.Organizer_ID,
    r.Resident_Name AS Organizer_Name,
    m.Society,
    m.Tower_ID,
    m.Sport,
    m.Match_Date,
    m.Start_Time,
    m.Duration_Hours,
    m.Players_Required,
    m.Entry_Fee,
    m.Facility,
    m.Match_Status,
    MAX(CASE WHEN LOWER(COALESCE(m.Match_Status, '')) IN ('cancelled', 'canceled')
             THEN 1 ELSE 0 END) AS Is_Cancelled,
    MAX(CASE WHEN m.Match_Date >= CURDATE()
                  AND (m.Match_Date > CURDATE() OR m.Start_Time > CURTIME())
                  AND LOWER(COALESCE(m.Match_Status, '')) NOT IN ('cancelled', 'canceled', 'completed')
             THEN 1 ELSE 0 END) AS Is_Active_Upcoming,
    -- Includes the organizer's YES response inserted when a match is created.
    COUNT(DISTINCT CASE WHEN UPPER(mr.Response) = 'YES' THEN mr.Resident_ID END) AS Players_Joined,
    COUNT(DISTINCT CASE WHEN mr.Response = 'MAYBE' THEN mr.Resident_ID END) AS Maybe_Responses,
    COUNT(DISTINCT CASE WHEN mr.Response = 'NO' THEN mr.Resident_ID END) AS Declined_Responses
FROM Matches AS m
LEFT JOIN Residents AS r ON r.Resident_ID = m.Organizer_ID
LEFT JOIN Match_Responses AS mr ON mr.Match_ID = m.Match_ID
GROUP BY m.Match_ID, m.Organizer_ID, r.Resident_Name, m.Society, m.Tower_ID,
         m.Sport, m.Match_Date, m.Start_Time, m.Duration_Hours,
         m.Players_Required, m.Entry_Fee, m.Facility, m.Match_Status;

CREATE VIEW vw_joyquest_facility_utilization AS
SELECT
    b.Booking_ID,
    b.Match_ID,
    b.Organizer_ID,
    b.Facility,
    f.Facility_Type,
    f.Capacity,
    b.Sport,
    b.Booking_Date,
    b.Start_Time,
    b.Duration_Hours,
    b.Total_Amount,
    b.Booking_Status,
    CASE WHEN LOWER(COALESCE(b.Booking_Status, '')) IN ('cancelled', 'canceled', 'rejected')
         THEN 0 ELSE 1 END AS Counts_Toward_Utilization
FROM Bookings AS b
LEFT JOIN Facilities AS f ON f.Facility_Name = b.Facility;

CREATE VIEW vw_joyquest_feedback AS
SELECT
    fb.Feedback_ID,
    fb.Match_ID,
    m.Sport,
    m.Tower_ID,
    m.Facility,
    m.Match_Date,
    fb.Resident_ID,
    fb.Rating,
    fb.Experience
FROM Feedback AS fb
LEFT JOIN Matches AS m ON m.Match_ID = fb.Match_ID;
