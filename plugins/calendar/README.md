# Calendar plugin

Ask the assistant what's on your calendar: today, tomorrow, any day, the
next week, or just "what's next?". It reads your Google Calendar or
Outlook calendar and doesn't change it.

Python standard library only. Works on Windows, macOS and Linux.

## Tools

| Tool | What it does |
|---|---|
| `events_today` | Your events for today |
| `events` | Events for one day (`day`: `today`, `tomorrow`, a weekday like `friday`, or a date like `2026-12-24`), or for several days with `days` (1-14) |
| `next_event` | Your next upcoming event, when it starts, and where |

Answers are short and easy to read aloud, for example:

> You have 2 events today: Standup at 9:30, Dentist at 15:00.

## Example requests

```
assistant ask "what's on my calendar today?"
assistant ask "do I have anything tomorrow?"
assistant ask "what does my week look like?"
assistant ask "am I free on friday?"
assistant ask "what's my next meeting?"

assistant call calendar__events_today "{}"
assistant call calendar__events "{\"day\": \"tomorrow\"}"
assistant call calendar__events "{\"day\": \"today\", \"days\": 7}"
assistant call calendar__next_event "{}"
```

## One-time setup

The plugin reads your calendar through its **private iCal (ICS) address**.
No passwords or logins are involved. You need the address once.

### 1. Copy your calendar's address

**Google Calendar**

1. Open <https://calendar.google.com> on a computer.
2. Click the gear icon, then **Settings**.
3. On the left, under **Settings for my calendars**, click your calendar.
4. Click **Integrate calendar**.
5. Copy **Secret address in iCal format** (it ends in `basic.ics`).

   If you don't see it, your work or school admin may have turned it off.

**Outlook.com or Microsoft 365**

1. Open Outlook on the web (<https://outlook.live.com/calendar> or
   <https://outlook.office.com/calendar>).
2. Click the gear icon, then **Calendar** > **Shared calendars**.
3. Under **Publish a calendar**, pick your calendar and
   **Can view all details**, then click **Publish**.
4. Copy the **ICS** link. Don't use the HTML link.

   Work accounts: your admin may have turned off publishing.

**Other calendars** (Apple iCloud, Fastmail, Proton, Nextcloud...): any
"subscribe", "share link" or "iCal/ICS" address works. `webcal://`
addresses work too.

### 2. Add it to the plugin

Open a terminal in this plugin folder and run (keep the quotes):

```
python calendar_plugin.py add "PASTE-THE-ADDRESS-HERE" Personal
```

The last word is an optional name. Add more calendars (work, family,
holidays) the same way; their events are merged.

### 3. Check it

```
python calendar_plugin.py status
```

This downloads each calendar, counts its events and shows your next event.

### Other commands

- `python calendar_plugin.py list`: list your calendars (the secret part of each address is hidden)
- `python calendar_plugin.py remove Personal`: remove a calendar (by name or number)

You can also edit `settings.json` by hand:

```json
{
  "calendars": [
    {"name": "Personal", "url": "https://calendar.google.com/calendar/ical/.../basic.ics"}
  ],
  "clock": "24h"
}
```

Set `"clock": "12h"` to hear times like "3:00 PM" instead of "15:00".

## Time zones

Times are shown in this computer's time zone. Events from other time zones
are converted.

Python reads time zones from the `tzdata` package. **On Windows, Python
doesn't include tzdata**, so install it once for the best results:

```
python -m pip install tzdata
```

Without it, the plugin still works. It uses the time zone rules that Google
and Outlook put inside the calendar file, understands Windows zone names
like "W. Europe Standard Time", and treats events in your own time zone as
local time. Only an event in another zone that the file doesn't describe
might be shown at the wrong hour. `status` tells you if tzdata is
missing.

## What it understands

- One-off, timed and all-day events, including multi-day events
- Repeating events: daily, weekly (on chosen weekdays), monthly (such as
  "the 15th" or "the 2nd Tuesday"), yearly, every N days, weeks or months,
  ending after N times or on a date, with skipped dates and single changed or
  cancelled occurrences
- Calendars from Google, Outlook/Exchange, iCloud and other standard
  iCalendar sources

Rare repeat rules (hourly, by week number or day of the year) show only the
first occurrence.

## Privacy

- The plugin only **reads** your calendar. It can't add, change or delete
  events.
- Your calendar is downloaded straight from Google, Microsoft or your
  calendar provider. The plugin sends nothing anywhere else.
- A copy is kept for 10 minutes in the `cache` folder so repeated questions
  are quick. Changes you make to your calendar can take up to 10 minutes to
  show (plus any delay on your provider's side).
- Event titles and times go to the assistant's model to write the answer.
  With a local model, they stay on your computer.
- **Treat the secret address like a password.** Anyone who has it can read
  your calendar. It's stored only in `settings.json` in this folder (git-
  ignored with `cache/`). If it leaks, reset it: Google: **Reset** next to
  the secret address; Outlook: unpublish and publish again. Then re-add it.

## Troubleshooting

- **"Your calendar isn't set up yet"**: do the setup above.
- **"refused its address (HTTP 404)"**: the address was reset or the
  calendar was unpublished. Copy it again, then `remove` and `add`.
- **"didn't return a calendar (iCal) file"**: you copied a web page link
  (such as Outlook's HTML link or Google's public URL) instead of the
  iCal/ICS address.
- **Times are off by an hour or more**: install tzdata (see above) and check
  your computer's time zone.
- **No internet**: the last downloaded copy is used if there is one.

## Credits

- [Google Calendar](https://calendar.google.com) and
  [Outlook.com / Microsoft 365](https://outlook.live.com/calendar) provide the
  calendar feeds.
- The iCalendar format is defined in
  [RFC 5545](https://www.rfc-editor.org/rfc/rfc5545). The plugin has its own
  small reader, written with the Python standard library.
