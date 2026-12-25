# Task: Redesign the UI/UX of RecallDesk

RecallDesk is my desktop "Knowledge & Reference Hub" for saved links, reels, videos and documents. Redesign the existing app's interface.

## Rules
- First read the codebase and tell me the UI framework and your plan. Keep the same framework and language.
- Change UI/UX only. Do not break search, sync, WhatsApp import, sharing, scan scope, saving, editing or deleting. Do not change or lose stored data.
- Work in the order below and let me check after each step.

## 1. Theme
Define colours once as tokens and use them everywhere, for both modes.

| Token | Dark | Light |
|---|---|---|
| Background | #0E1320 | #FFFFFF |
| Panel | #151C2C | #F3F5F9 |
| Text | #EEF2FA | #131A2A |
| Muted text | #A3AEC4 | #556077 |
| Border | #2B354C | #D8DEEA |
| Selected | #22335C | #DBE6FF |
| Accent text | #8FB0FF | #1D4CC0 |
| Primary button (white text) | #2459D6 | #2459D6 |

Font: Figtree, falling back to Segoe UI. Radius: 10px. Spacing in steps of 4px.

## 2. Layout
Three columns: left menu, list (flexible), detail panel (420px).

## 3. Left menu (collapsible)
- Expanded 232px (icon + label + count). Collapsed 68px (icons only, with tooltips).
- A ☰ button at the top toggles it. Shortcut: Ctrl+B.
- Automatic: collapse when the window is narrower than 1200px, expand when it is 1200px or wider.
- A manual toggle overrides the automatic behaviour and is remembered after restart.
- Animate width over about 200ms, ease-in-out. The list resizes smoothly. The menu pushes content and never covers it.
- No expand on hover.
- Items: "+ Add link or file" button; All sources, Needs a note, Documents, Saved links; Sources: YouTube, Instagram, LinkedIn, WhatsApp; at the bottom Import WhatsApp chat, Settings (theme, share, scan scope).

## 4. List
- Replace the Type / Title / Category / Date / Summary table with rows 62px high: 44px thumbnail (or coloured source tile), title, one line of context (source or note), date.
- Group by Today, Yesterday, then date.
- Titles: use the fetched caption or page title. Otherwise use the note, then "Instagram reel · <ID>". Never show a bare "Instagram".
- Items with no note show "+ Add a note", which edits inline.
- Keep scrolling smooth with large lists.

## 5. Search
- One search box covering titles, notes and transcripts. Search as you type (250ms delay). Ctrl+K focuses it. Remove the Search button.
- Filter chips: All, Videos, Posts, Documents, This week.
- Move Sync into Settings or run it automatically, with a small status message.

## 6. Detail panel
- Order: thumbnail, title, source and date, actions, "Your note", topics, transcript.
- Actions: Open post (primary), Copy link, ⋯ (Edit, Delete).
- Auto-save notes and topics and show "Saved automatically". Remove the three Save buttons.
- Delete needs a confirmation.
- Hide the transcript section when it only repeats the source name.

## 7. Fixes
- The "Scan Scope" button text is clipped.
- Replace the footer "Share :8765" with plain wording such as "Sharing on (port 8765)".
- Check why the footer shows 152 docs and 127 links while the list shows 200 items. If 200 is a limit, show "200 of N".

## Done when
Both themes work, nothing is clipped at 1024px and 1920px widths, text is readable, and all existing features still work.
