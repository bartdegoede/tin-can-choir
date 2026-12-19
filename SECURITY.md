# Security

Tin Can Choir runs on your own machine. It stores tasks and replies in a local SQLite database (`.choir/choir.db` by default) and does not upload that database. The agent tools it calls may contact their own services.

Treat the database and any exported transcripts as private. They contain the full text of tasks and replies, which can include code, file paths, and anything else the agents were shown.

## Supported versions

Only the latest release and the `main` branch receive security fixes.

## Reporting a vulnerability

Do not open a public issue for a security problem.

Use GitHub's private vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability**. Include what you found, how to reproduce it, and which version or commit you tested.

You should get an acknowledgement within a week. Please give the maintainer a reasonable chance to fix the problem before publishing details.
