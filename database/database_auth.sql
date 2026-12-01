-- JoyQuest Phase 3 support tables only.
-- Run against the already existing joyquest database after confirming the
-- original Residents, Matches, and other project tables are present.
-- These statements never drop, recreate, or replace project data.

CREATE TABLE IF NOT EXISTS User_Accounts (
    Resident_ID VARCHAR(10) PRIMARY KEY,
    Password_Hash VARCHAR(255) NOT NULL,
    Is_Active BOOLEAN NOT NULL DEFAULT TRUE,
    Created_At TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (Resident_ID) REFERENCES Residents(Resident_ID)
);

CREATE TABLE IF NOT EXISTS Notifications (
    Notification_ID VARCHAR(15) PRIMARY KEY,
    Resident_ID VARCHAR(10) NOT NULL,
    Match_ID VARCHAR(10) NOT NULL,
    Title VARCHAR(150) NOT NULL,
    Message VARCHAR(500) NOT NULL,
    Is_Read BOOLEAN NOT NULL DEFAULT FALSE,
    Created_At TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_notifications_resident_created (Resident_ID, Created_At),
    CONSTRAINT fk_notifications_resident
        FOREIGN KEY (Resident_ID) REFERENCES Residents(Resident_ID),
    CONSTRAINT fk_notifications_match
        FOREIGN KEY (Match_ID) REFERENCES Matches(Match_ID)
);

