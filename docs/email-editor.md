# The email editor

Since v1.933.0. A Desk page, **`/desk/email-editor`**, where the person who maintains the email
templates changes their words and pictures without touching HTML. The operations manager asked for it
so that a non-technical staff member could look after the templates and swap their pictures. It edits
both kinds this app has:

- **Personal and library templates** (Email Template): the sixteen starters and the four personal
  1-on-1 templates of [`email-design-system.md`](email-design-system.md#personal-email-templates-and-signatures),
  and any made since. Each is drawn as a letter in Gmail's own type, because Gmail is where they are
  sent from.
- **Campaigns** (Newsletter, [`email-campaigns.md`](email-campaigns.md)): drawn inside the campaign
  shell (`email_style.wrap`), with its stripe, tagline, advertisement notice and footer, exactly as a
  recipient sees it.

It opens from the page's list or from **Edit in the email editor** on either form
(`public/js/email_editor_link.js`). The form shows that button only to someone who can change the
record; anyone else could open the page and find it read-only. The code is `marketing/page/email_editor/` (the page),
`api/email_editor.py` (the server) and `email_markup.py` (the template to editor and back).

## What a person can do

- **Change the words.** Type in the email. A campaign can also switch a block between paragraph,
  heading and small heading; both kinds take bold, italic, links and lists. Undo and Redo are the
  browser's own.
- **Move and remove placeholders.** Every merge field, condition and component is a blue chip that
  says what it is in words: *Their first name*, *If Valid till ▸* … *◂ End of if*, *Date: Valid till*,
  *Button: BOOK A VISIT*. A chip cannot be typed into, so its code cannot be damaged; it can be
  selected, moved with cut and paste, or removed. A campaign's buttons and callouts draw as they will
  be sent.
- **Insert.** Placeholders from a short list (a campaign: the recipient's names, Account and email; a
  personal template: their first name, your name, your phone, your sign-off), a field of the template's
  record (personal templates; only fields the person may read, field-level permission included), or
  a button (campaigns: words and a web, email or phone link; *Change button* edits one).
- **Pictures** (campaigns only). *Insert picture*, or select a picture and *Replace picture*, or drop or
  paste one in. It uploads, and asks for a short description for people whose email hides pictures.
  A replaced picture keeps its place and is never drawn wider than before.
- **Preview.** A campaign is rendered as *Send a test to me* would render it, for the person
  previewing; a personal template against a record they pick, signed in full or with their first
  name. Nothing is saved and nothing is sent. The subject is checked the same way as the body: a
  placeholder it adds must be one the editor offers.
- **Save.** Unsaved changes stay in the page when the person goes elsewhere in the Desk and come back
  with the template; closing the tab asks first. With nothing changed, Save says so and writes nothing.

## What it refuses, and why

A template is changed only by the person's own save, and never in a way they did not see.

| Refused | Why |
|---|---|
| Opening for editing without write permission, or a campaign that has started sending (Sending, Paused, approved again to resume, Sent or Stopped) | The record's own rules (`rules.started`). It opens read-only and says why |
| A placeholder between a table's rows, inside a tag's name or attribute list, or in a style block | A browser moves those when it reads the HTML, so the template would come back changed. It opens read-only, to be edited in the form |
| A template the browser would change at all | When a template opens, the page sends the browser's version straight back (`check`); if it would not turn into the stored template, it opens read-only |
| A Markdown campaign | Switch it to Rich Text or HTML in the form first |
| Saving after someone else saved | The save names the template's `modified` from when it opened |
| A chip whose code was lost or damaged | Its label would be saved in place of the placeholder |
| Words typed with `{{`, `{%` or `{#` | A template reads those as code |
| A placeholder the editor did not make | A chip pasted from another page can carry any code; one copied within the template is fine |
| Placeholders that no longer fit together (an *If* without its *End of if*) | The template would not render |
| A placeholder holding `<`, `>` or `&` in a field frappe cleans on save | The cleaner would rewrite it (below) |
| A `javascript:`, `vbscript:` or `data:` link, or a picture written into the email itself | Mail programs block them, or run them |
| A subject or body that is one line ending in `.html`, `.txt`, `.md` or another template ending | frappe 16.63.2's `render_template` asks `guess_is_path` first, whatever `is_path` says, and would read it as the name of a file in an app rather than send it as written. Preview holds the stored subject to the same rule when the page posts none |

After the save, the placeholders as stored are compared with what was sent. If the save changed one,
it is rolled back and nothing is kept. A save that would store exactly what is stored already is not
made at all: no new version, no new `modified`, no save hooks.

The subject is put on one line: runs of spaces and line breaks between placeholders become one space,
and each placeholder is kept exactly as written, so a stored subject with odd spacing inside a
placeholder still reads as that placeholder.

## Pictures are public

An email client fetches a picture without signing in, so a picture uploaded here is a **public**
File, attached to its campaign. Nothing else in the app becomes public through the editor. Each
picture is re-encoded on the way in:

- the camera's metadata goes, including the place a phone photo was taken, its comment and XMP;
- the photo is turned upright;
- it is shrunk to at most 1600 pixels wide, about twice the 776-pixel column, for sharp phone screens;
- it gets a name of its own, `email-picture-<random>.jpg`, because the uploaded name can carry a
  person's or a site's name.

JPG, PNG and GIF are accepted. A JPG that holds a second picture (Pillow calls it MPO; many phone
and camera photos do) is a JPG, and only its first picture is kept. A GIF is written again frame by
frame, so it stays animated but keeps only its frames, timing and looping, at most 3 MB; a comment, an
XMP block or bytes after its end do not reach the public file. The frames are counted and measured from
the GIF's own bytes before Pillow reads any of them. `_gif_canvases` is a line-for-line copy of how
Pillow 13.0 finds each frame, quirks included: an extension whose first sub-block is empty, and a
NETSCAPE2.0 block with no loop count, make Pillow read the bytes after them as sub-blocks, and a walk
that read the blocks more sensibly counted different frames from the ones Pillow then decoded. A test
holds the two to the same answer, frame by frame, and Pillow's own count, taken without decoding,
must match before any frame after the first is read; a GIF whose bytes end inside a frame is refused
in words. The copy holds only for the Pillow releases it was checked against (`GIF_PILLOW`: 12.3 and
13.0); on any other, a GIF is refused with a note to use a JPG or PNG, because frappe's updates can move
Pillow. Before adding a release, read its `GifImagePlugin._open` and `_seek` and run the editor's tests
on it. Pillow sets aside memory for a frame
when it moves to it, before that frame's size can be checked, and a later frame can make the picture
larger than the GIF declared. So a GIF is refused past 300 frames, past 30 million pixels for all
frames together (about 120 MB decoded), or with one frame past that. A GIF that would play for longer
than one frame's delay can hold (655,350 ms, about 11 minutes) is shortened in proportion, because
Pillow joins unchanged frames that follow each other and adds up their delays, and a longer total
cannot be written. A HEIC photo must be exported as JPG
first. A picture too large for Pillow to open safely is refused as too large. The upload is the editor's own endpoint rather than frappe's
FileUploader, which shrinks files over 200 KB to 1024×768, keeps metadata, and has no setting for any
of it.

## Who can use it

The page is open to every Desk user; the template decides. Saving needs write permission on it. On
prod that is **System Manager, Agent or Agent Manager** for an Email Template and **Newsletter
Manager** for a campaign. Giving the template maintainer one of those roles is the operations
manager's call and is not part of this change. A campaign's own rules still apply: a change to an
approved campaign takes its approval back.

## How it works

- **No editor library.** The browser's own editing (`contenteditable` and `execCommand`), in an
  iframe. An editor with a document model of its own (Quill, ProseMirror, TinyMCE) rebuilds the HTML
  into that model, and email HTML (tables, inline styles, conditional comments) does not survive the
  trip. The page is 37 KB of plain JavaScript and 3 KB of CSS, with no dependency.
- **The frame runs nothing.** The edit frame is sandboxed without scripts (`allow-same-origin`
  only), so nothing in a template can run in the Desk; the page reaches in to edit it. Chrome was
  checked: the page's listeners, `execCommand` and shadow roots work in such a frame, and an inline
  handler in the content is blocked.
- **Placeholders travel encoded.** `email_markup.to_design` turns each Jinja construct into a chip
  carrying it in base64 (`data-ee`), or into a private-use token inside an attribute (`href="{{ url
  }}"`). `to_source` tidies the tags first (`<b>` to `<strong>`, the editor's own attributes out),
  then lifts the chips and tokens out, and puts the constructs back last, so nothing done to the HTML
  can reach inside one. A chip's preview is drawn in its shadow root, which the browser never writes
  out.
- **Tested against a real browser.** `tests/data/email_editor_browser_round_trip.json` is what
  Chromium wrote back for every starter and personal template, in the page's own sandboxed frame. Each
  one turns back into its template byte for byte. `tests/test_email_editor.py` holds that, and a
  stand-in written the way a browser writes HTML covers templates added later.
  `scripts/test_email_editor.mjs` tests the page's own helpers (links, paste, pictures) and the form
  buttons under node. CI runs the suite in its own pytest step at the end of `unit-tests-2` in
  `.github/workflows/ci-suites.yml`, after installing Pillow and nh3 at frappe 16.63.2's pins; the
  node harness runs from inside it.

## Traps worth knowing

- **frappe cleans Text Editor and HTML Editor fields on every save** (`BaseDocument._sanitize_content`,
  frappe 16.63.2): text becomes HTML with `<`, `>` and `&` as entities, *including inside a
  placeholder*. So `{% if a > 1 %}` saved in an Email Template's `response` becomes
  `{% if a &gt; 1 %}`, and the template breaks. Code fields (`response_html`) are not cleaned. The editor
  writes the strings it makes with `<`-style escapes (`email_markup.jinja_string`), which Jinja
  reads back as the characters, and refuses to save a placeholder the cleaner would rewrite.
- **A browser writes every attribute in double quotes.** `title='{{ "a" }}'` comes back as
  `title="…"`, and putting the placeholder back would end the attribute early. `to_source` quotes the
  value with whichever mark the placeholder does not use, and a placeholder that uses both is refused
  when the template opens.
- **Jinja's own tokenizer cannot find the placeholders.** It drops the whitespace around `{{-`, so the
  tokens do not add back up to the source. `email_markup.constructs` scans the source itself, strings,
  escapes and `{% raw %}` included.

## Not checked yet

Not run on a bench: the page, the endpoints and the save have the bench-free suite only. The first
check on TEST is to open a starter template, change a word, preview it against a record, and save; then
a campaign with a picture. Nothing is sent by any of it.
