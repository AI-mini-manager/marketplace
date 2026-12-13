# Timers & Reminders

Ask for a timer or a reminder and get a pop-up notification with a sound when
it's due. Reminders are handed to Windows Task Scheduler, so they still go off
after you close the assistant or restart your PC.

Python standard library only. Nothing to set up.

| Tool | What it does |
|---|---|
| `set_timer` | Countdown timer: `minutes` and/or `seconds`, optional `label` (e.g. "pasta") |
| `remind_me` | Reminder with a `message`, either `in_minutes` (e.g. 30) or `at` (e.g. `17:30`, `5:30 pm`, `tomorrow 9:00`, `2026-12-14T09:00`) |
| `list_reminders` | Timers and reminders still waiting, with their numbers and how long is left |
| `cancel_reminder` | Cancel by number (`id`) or by words from it (`text`); `text = "all"` cancels everything |

## Example requests

- "Set a timer for 10 minutes."
- "Pasta timer, 8 minutes 30 seconds."
- "Remind me to call mom at 17:30."
- "Remind me in 45 minutes to take the laundry out."
- "Remind me about the dentist tomorrow at 9."
- "What reminders do I have?"
- "Cancel the laundry reminder." / "Cancel reminder 3."

A clock time that has already passed today means tomorrow ("remind me at 8:00"
in the evening is for 8:00 the next morning). A date without a time means 09:00.

## How it works

- **Windows:** each timer or reminder becomes a one-time task in Task Scheduler,
  in the folder `\AssistantReminders\` (open *Task Scheduler* to see them). It
  runs only while you're signed in; if the PC was off or asleep at the due
  time, it fires as soon as you're back. When due, the task runs `fire.ps1` in a
  hidden Windows PowerShell 5.1 window, which shows a toast notification that
  stays until you dismiss it, plays `Alarm01.wav`, and then deletes its own
  task. If toasts aren't available it falls back to a tray balloon, then to a
  `msg` pop-up. If a task can't be created at all, a background process waits
  instead (that one does not survive a restart).
- **macOS:** a background process waits, then shows a notification with
  `osascript` and plays a sound.
- **Linux:** a background process waits, then calls `notify-send` and plays a
  sound with `canberra-gtk-play` or `paplay` if present.

On macOS and Linux, reminders are lost if you log out or restart before they
are due.

## Your data

Reminders are stored in `reminders.json` in this folder, and `fired.log` keeps
a short log of the notifications that were shown. Both stay on your computer
and are kept when the plugin updates. Reminders that have gone off are removed
from the list automatically.

## Troubleshooting

- **No pop-up, but you hear the sound:** Do Not Disturb (Focus) is on, or
  notifications for *Windows PowerShell* are turned off in
  Settings > System > Notifications.
- A PowerShell window may flash for a moment when a reminder fires.
- Set the environment variable `REMINDERS_BACKEND=process` to skip Task
  Scheduler and use a background process instead.

## Credits

No third-party services or libraries. Notifications use Windows' built-in
toast API, `notify-send` on Linux and `osascript` on macOS.
