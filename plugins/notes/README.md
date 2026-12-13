# Notes & To-dos

Jot down notes and keep to-do and shopping lists just by asking. Everything is
saved as plain markdown files on your own computer, so you can also open and
edit them in Notepad, VS Code or Obsidian.

Python standard library only. Nothing to set up.

| Tool | What it does |
|---|---|
| `add_note` | Save a note (`text`, optional `title`). Using the title of an existing note adds the text to it |
| `find_notes` | Search note titles and text, and to-do items, for some words; with no words, list your notes |
| `read_note` | Read one note in full by its `title` (part of the title is enough) |
| `add_todo` | Add an item to a list (`text`, `list` default `todo`) |
| `list_todos` | Show a list, numbered (`list`, or `all`; `include_done` to also show finished items) |
| `complete_todo` | Tick off an item by its number or some words from it |
| `delete_todo` | Remove an item from a list completely |

## Example requests

- "Make a note: the wifi password is tulip-42."
- "Add 'puzzle for grandma' to my gift ideas note."
- "What did I write about the wifi?"
- "Read me my gift ideas note."
- "Add milk to the shopping list."
- "What's on my to-do list?"
- "Tick off number 2 on the shopping list." / "I called the plumber, check it off."
- "Remove eggs from the shopping list."

## Where your notes are saved

By default in **Documents\Assistant Notes** (the real Documents folder, also
when Windows keeps it in OneDrive; `~/Documents/Assistant Notes` on macOS and
Linux):

```
Assistant Notes/
  Gift ideas.md            one file per note
  Wifi.md
  To-dos/
    todo.md                one file per to-do list
    shopping.md
```

- **Notes are one markdown file each**, named after the title and starting
  with `# Title`. One file per note keeps each note easy to find, open, edit,
  sync or delete by itself, and works well with apps like Obsidian. A note
  without a title is named after its first few words. Adding to an existing
  note appends a new paragraph.
- **To-do lists** live in the `To-dos` subfolder, one file per list, with
  standard markdown checkboxes: `- [ ] buy milk` (open) and `- [x] eggs`
  (done). Lines you add by hand in the same format are picked up too, and
  other lines in the file are left alone. "Shopping list", "my shopping" and
  "shopping" all mean the same list; the default list is `todo`.
- Numbers in `list_todos` count only the open items, so "tick off 2" always
  means the second item you were shown.

### Using a different folder

Either set the environment variable `NOTES_DIR`, or create `settings.json` in
this plugin's folder:

```json
{"notes_dir": "D:\\Dropbox\\Notes"}
```

`NOTES_DIR` wins if both are set. `settings.json` is kept when the plugin
updates.

## Credits

No third-party services or libraries.
