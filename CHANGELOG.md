# Changelog

What's new. The first part of each section is for everyone; "Technical notes" is for developers.

## Unreleased

- Claude usage no longer drops to `--` when its login expires, about every eight hours. The widget now has Claude Code renew the login.
- A brief network problem no longer blanks Claude usage. The last reading stays for up to an hour.

### Technical notes
- An expired login runs `claude -p /usage`, behind a lock shared by all bars. Set `CLAUDE_BIN` if Claude Code is not on the shell's PATH.
- Synced the shared workflow files from luinbytes/workflow.
