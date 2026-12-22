# Seatcast tab

A Chrome extension that opens Virginia Tech's own grade page (University Data Commons) for a Seatcast course in its own window at the right of the screen. The live site doesn't depend on it.

Not affiliated with or endorsed by Virginia Tech.

## What it does

- **On Seatcast:** each course heading and watch ticket gets a "Grades tab" button. It opens VT's UDC grade page, already filtered to that course, in a window docked at the right of the screen. The next course reuses the same window.
- **On VT's UDC grade page:** a small "Seatcast" tab shows the course's Seatcast sections (CRN, a green dot when open and red when full, days and times, professor, when it was last checked) and the courses you watch or opened recently. Click one to switch.
- **On Rate My Professors,** when you got there from a Seatcast link in the last 30 minutes: the same tab, with that professor's sections highlighted.
- **Your CRNs:** clicking a section's CRN (which also copies it) or its Register button on Seatcast keeps that section. The tab and the toolbar popup list your watched sections, then the ones you clicked: CRN, course, professor and a live open/full dot, with a Copy button and an "Open HokieSPA" link.
- **On HokieSPA** (VT's registration pages, after you sign in): the tab opens with your CRNs in large type, ready to copy into the add/drop boxes. It reads nothing from those pages, never fills in the form and never registers you.
- **On VT's Class Search** (classes.vt.edu): beside each section's professor, a Seatcast chip with that professor's past grades in the course (A %, GPA, terms), a Rate My Professors search and Seatcast's open/full dot. It reads only the course code, CRN and professor shown in each result; only the course code goes to Seatcast. The names stay in your browser and fill in "Professor not listed by VT yet" in Your CRNs.
- **Registering on Class Search:** the tab sits there too. Its Copy button copies the course name (like "CS 2104") for VT's search box, and every CRN on the page that's in your tab turns green with "✓ In your Seatcast tab". The matching happens in your browser.
- **Toolbar button:** the same lists.

## What it never does

- Its only network requests are to Seatcast's own API, for a course's sections and grade history. It makes none to VT or Rate My Professors; the only traffic there is your browser opening the page you clicked.
- Never reads grades, HokieSPA or Rate My Professors pages. On VT's grade page it reads only the address, to know which course is on screen; on Class Search it scans the page for each result's course code, CRN and professor.
- Doesn't frame VT's page or strip its headers (UDC forbids framing), and never loads pages in the background.
- Stores only the courses and sections you watch or click, professor names with their CRNs, and whether you left the tab open, in Chrome's local storage. Permissions: `storage`, plus access to `seatcast.net` for its API.

See the [privacy policy](PRIVACY.md).

## Try it

1. Chrome, `chrome://extensions`, turn on Developer mode.
2. "Load unpacked" and pick this `extension/` folder.
3. Open https://seatcast.net, search a course, click "Grades tab".

UDC's course filter needs the title exactly as UDC lists it; when VT renames a course, the page opens with only the subject picked.

## Tests

```bash
node --test extension/tests/*.test.mjs
```

The browser run uses stub pages, so it makes no requests to Seatcast or VT. It needs Playwright installed somewhere:

```bash
NODE_PATH=/path/to/node_modules node extension/tests/e2e.mjs
```
