"""Print account-linked bug reports for the server operator."""

import json
import os
import sqlite3


def main():
    db = sqlite3.connect(os.environ.get("POKER_DB", "/data/poker.db"))
    db.row_factory = sqlite3.Row
    rows = db.execute(
        "SELECT bug_reports.id, users.username, bug_reports.table_id, bug_reports.subject, "
        "bug_reports.description, bug_reports.created_at, bug_reports.status "
        "FROM bug_reports JOIN users ON users.id = bug_reports.user_id "
        "ORDER BY bug_reports.id DESC")
    for row in rows:
        print(json.dumps(dict(row)))


if __name__ == "__main__":
    main()
