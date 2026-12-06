---
name: LP Buddy
description: A concordance leaf for what was said in Lakepointe's Live Free episodes and weekend sermons.
colors:
  ink: "#141414"
  page: "#f7f7f7"
  margin: "#595959"
  rule: "#d9d9d9"
  sheet: "#ffffff"
  ember: "#f04b28"
  ember-hot: "#ff5a36"
  wash: "#fde8e4"
  danger: "#7a2418"
  disabled: "#e6e6e6"
typography:
  display:
    fontFamily: "Archivo, ui-sans-serif, system-ui, sans-serif"
    fontSize: "clamp(2.25rem, 5vw, 3.75rem)"
    fontWeight: 800
    lineHeight: 1.05
    letterSpacing: "-0.035em"
  lookup:
    fontFamily: "Archivo, ui-sans-serif, system-ui, sans-serif"
    fontSize: "clamp(2rem, 4.6vw, 3.25rem)"
    fontWeight: 800
    lineHeight: 1.12
    letterSpacing: "-0.03em"
  title:
    fontFamily: "Archivo, ui-sans-serif, system-ui, sans-serif"
    fontSize: "1.125rem"
    fontWeight: 800
    lineHeight: 1.2
    letterSpacing: "-0.02em"
  note:
    fontFamily: "Literata, Iowan Old Style, Palatino, Georgia, serif"
    fontSize: "1.1875rem"
    fontWeight: 400
    lineHeight: 1.7
  passage:
    fontFamily: "Literata, Iowan Old Style, Palatino, Georgia, serif"
    fontSize: "1.0625rem"
    fontWeight: 400
    lineHeight: 1.65
  body:
    fontFamily: "Archivo, ui-sans-serif, system-ui, sans-serif"
    fontSize: "1.0625rem"
    fontWeight: 400
    lineHeight: 1.55
  small:
    fontFamily: "Archivo, ui-sans-serif, system-ui, sans-serif"
    fontSize: "0.9375rem"
    fontWeight: 400
    lineHeight: 1.55
  location:
    fontFamily: "Archivo, ui-sans-serif, system-ui, sans-serif"
    fontSize: "0.8125rem"
    fontWeight: 500
    letterSpacing: "0.02em"
    fontFeature: "tnum"
  label:
    fontFamily: "Archivo, ui-sans-serif, system-ui, sans-serif"
    fontSize: "0.8125rem"
    fontWeight: 500
    letterSpacing: "0.12em"
rounded:
  none: "0px"
spacing:
  xs: "8px"
  sm: "12px"
  md: "16px"
  gutter: "18px"
  lg: "36px"
  column-gap: "56px"
  xl: "72px"
components:
  button-search:
    backgroundColor: "{colors.ember}"
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.none}"
    padding: "0 18px"
    height: "44px"
  button-search-hover:
    backgroundColor: "{colors.ember-hot}"
    textColor: "{colors.ink}"
  button-search-disabled:
    backgroundColor: "{colors.disabled}"
    textColor: "{colors.margin}"
  button-quiet:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.none}"
    padding: "0 18px"
    height: "44px"
  button-quiet-hover:
    backgroundColor: "{colors.wash}"
    textColor: "{colors.ink}"
  input-lookup:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    typography: "{typography.lookup}"
    rounded: "{rounded.none}"
    padding: "0"
  input-inline:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    rounded: "{rounded.none}"
    padding: "8px 0"
    height: "44px"
  location-mark:
    textColor: "{colors.margin}"
    typography: "{typography.location}"
    width: "4.75rem"
---

# Design System: LP Buddy

## Overview

**Creative North Star: "The Concordance"**

The whole system is one printed reference leaf read in kitchen-table daylight. A topic is set as a headword, a short note sits beneath it, and every place it was said is listed as a ruled entry with its time in the margin. Nothing floats, nothing is boxed; structure comes from hairline rules, two columns, and the difference between an apparatus face and a reading face.

Density is that of a good reference book: generous leading in the reading text, tight tracking in the heavy sans headings, and small tabular figures doing the navigation work in the margin. Color is almost absent. The page is near-white, the type is near-black, the margin is a mid gray, and a single ember orange marks only the places where the reader acts or has just acted.

The world refuses a chat box, a church landing page, and a podcast grid. Entries are rules and columns, not cards.

**Key Characteristics:**
- One leaf, one column of apparatus, max 1080px wide, no panels or cards.
- Archivo is the apparatus (running head, headword, labels, times); Literata is the note and the passages.
- Hairline rules (1px) separate entries. The search is a square white field on the gray Explore band.
- Times sit in the outer margin in tabular figures and link to the moment.
- Square corners throughout.

## Colors

A grayscale reference leaf with one ember accent reserved for action.

### Primary
- **Ember** (`colors.ember`): the "Explore" and "This week" heads, the Search button on hover, focus outlines, and the hover/active state of a location or link underline. It is never body text.
- **Hot Ember** (`colors.ember-hot`): hover fill of the speaker-save button only.
- **Ember Wash** (`colors.wash`): text selection and the hover fill of quiet buttons. The only tinted area the page ever shows.

### Neutral
- **Ink** (`colors.ink`): primary text, the headword, link underlines at rest, the Search button fill, and the lookup prompt.
- **Page** (`colors.page`): the leaf itself; the only background.
- **Margin Gray** (`colors.margin`): imprint, meta lines, reference lines, and citation times at rest.
- **Field** (`#e4e4e4`): the Explore band, edge to edge. The lookup sits on it in white.
- **Hairline** (`colors.rule`): the 1px rule above each passage and under inline inputs.
- **Sheet** (`colors.sheet`): declared white; reserved, not currently painted on the page.
- **Disabled Gray** (`colors.disabled`): the Search button while a search is running.
- **Oxide** (`colors.danger`): error text. Text only, no fills or banners.

### Named Rules
**The Three Places Rule.** Ember appears on the two section heads, the Search button when it is hovered, and the active location. Focus outlines and link-underline hovers are the only other permitted ember. If ember appears anywhere else, it is wrong.

**The No Surface Rule.** There is one background, the page. Depth and grouping never come from a tinted panel.

## Typography

**Display Font:** Archivo (with ui-sans-serif, system-ui)
**Body Font:** Literata (with Iowan Old Style, Palatino, Georgia) for reading; Archivo for apparatus
**Label Font:** Archivo Medium, uppercase and tracked

**Character:** Archivo is the index: heavy, tight, and mechanical, it names things and points to them. Literata is the text: calm, bookish, set with long leading so the answer and quoted passages read as something said, not something displayed.

### Hierarchy
- **Display / Headword** (800, `clamp(2.25rem, 5vw, 3.75rem)`, 1.05, -0.035em): the asked topic once a search is set, balanced, max 18ch. The largest type on the page.
- **Lookup** (Literata 400, 1.25rem, 1.45): the search field, ink including the prompt. It stays this size after a search so the headword owns the scale.
- **Title** (800, 1.5em, 1.2, -0.02em, ember): "Explore the podcast & sermons" and "This week". Episode titles stay ink at 1.125rem.
- **Note** (Literata 400, 1.1875rem, 1.7): the written answer, max 68ch, preserves line breaks.
- **Passage** (Literata 400, 1.0625rem, 1.65): quoted transcript. This week chapter lines use body (Archivo 400, 1.0625rem, 1.55).
- **Body** (400, 1.0625rem, 1.55): base apparatus text.
- **Small** (400, 0.9375rem, 1.55): the imprint (max 68ch) and error text; meta lines run at 0.875rem.
- **Location** (500, 0.8125rem, 0.02em, tabular figures): margin timestamps and the colophon count.
- **Label** (500, 0.8125rem, 0.12em, uppercase): button text. The inline show name ("Live Free", "Sermon") uses the same treatment at 0.75rem / 0.14em in ink, inside the meta line.

### Named Rules
**The Two Faces Rule.** Archivo names and points; Literata is what was said. Never set a quotation or the answer in Archivo, and never set a heading, time, or control in Literata.

**The Headword Owns Scale Rule.** Only one element at a time carries display size: the empty lookup before a search, the headword after it.

## Layout

A single centered leaf (max 1080px, padding 36px 40px 96px on desk; 24px 18px 72px at 720px and below). Vertical rhythm is set by the section breaks: 36px from the imprint to the lookup and between episodes, 40px from the lookup to the result. This week is the same leaf, not a second surface: 72px of the page (56px on a phone) and then a full-bleed 2px ink rule close the search, and the section head sits 28px under that rule (24px on a phone).

This week entries form a grid: one column on a phone, two equal columns with a 56px gap above 720px. Each passage is its own two-column grid of a 4.75rem margin for the time and the reading column, with 14px between them and 18px beneath each entry. On desk, even-numbered This week passages mirror so the time sits in the outer margin at the right, right-aligned; on a phone the time always leads the line. Search results stay one column at every width. Places from the same episode share one sheet, and each place keeps its time at the start of the line.

The Explore band is field gray, full bleed, and holds the heading, the lookup, and the result. The lookup is a square white field: the prompt, then the Search button inside it, vertically centered. On a phone it stacks and the button goes full width inside the same field. Reading measures are capped at 68ch.

### Named Rules
**The Outer Margin Rule.** On This week, the time belongs in the outer margin of its column: left in the left column, right in the right column, and at the start of the line on a phone. In search, the time always leads the line.

## Elevation & Depth

The system is completely flat. There are no shadows, no blurs, no raised surfaces. Hierarchy comes from type scale and weight, grouping comes from 1px hairline rules and whitespace, and the search is a field rather than another rule. The only motion is the result opening like a leaf being uncovered: a top-to-bottom clip reveal over 220ms on `cubic-bezier(0.16, 1, 0.3, 1)`, removed entirely under reduced motion.

### Named Rules
**The Ruled Not Raised Rule.** If something needs separating, draw a hairline above it. Never lift it.

## Shapes

Square and ruled. Entries stay on hairlines: a 1px rule above each one, a 1px rule under inline inputs. The lookup is a square white field on the Explore band.

## Components

### Buttons
Blunt, typographic, and square.
- **Shape:** square corners (0px), minimum 44px tall, 18px side padding.
- **Primary (Search):** square ink fill with white label text, Archivo Medium uppercase at 0.12em tracking, sitting inside the white lookup field.
- **Hover / Focus:** hover fills the button with ember and keeps the white label. Focus draws a 2px ember outline around the whole lookup, offset 3px. While searching, the button goes disabled gray with margin-gray text and the label reads "Searching".
- **Quiet (Save speaker):** transparent with ink label; hover fills with ember wash.

### Inputs / Fields
- **Lookup:** square, white, Literata 400 at 1.25rem, auto-growing to its content. The prompt is ink. A short Archivo body line sits between the Explore heading and the field and states how much of each show is searchable, plus the last update. No underline.
- **Inline (speaker correction):** transparent, 1px hairline beneath, 8px vertical padding, 0.875rem, 44px minimum height.
- **Focus:** 2px ember outline, 3px offset, on every focusable element.
- **Error:** oxide text in the small size directly under the lookup; no box.

### Navigation
There is no navigation bar. The running head "LP Buddy" (title style) with the plain imprint beneath it is the whole masthead.

### Passage Entry (signature)
The unit of the concordance. A hairline rule on top, 12px above the content, the time in the margin column and the reading column beside it. The reading column holds a Literata quotation or, in This week, an Archivo chapter line. Citation times and This week chapter times rest in ember, because they open the moment, and take an ember-wash highlight on hover and focus. Search places from one episode share a square white sheet on the Explore band. The sheet opens with the episode title, linking to the video, then the show, date, and people. Each place inside is a ruled entry: the time, the speaker when one is labeled, the quotation, and “View this on YouTube” opening that same timestamp. A quotation longer than about three lines fades into the white sheet; choosing it opens the rest of that place in line, and “Show less” closes it. Chapter lines and episode links are underlined 1px at 0.16em offset in ink, with ember as the hover underline color.

### Edition Head
An episode in "This week" is its own chunk, opened by a 1px ink rule across the leaf. The first sits 20px under the section head; each one after has 44px of the page above that rule, then 18px from the rule to the title. The title is Archivo 800, linking to the video (underline on hover only), then a 0.875rem margin-gray meta line that begins with the tracked uppercase show name in ink, followed by date, duration, and people separated by middle dots. Its chapters follow as passage entries on the lighter hairline, so the ink rule marks the episode and the hairlines mark the chapters inside it.

## Do's and Don'ts

### Do:
- **Do** separate entries with a 1px hairline in `colors.rule` above each one, never a box.
- **Do** put the time in the outer margin in Archivo Medium tabular figures, 4.75rem wide.
- **Do** set the answer and every quotation in Literata with 1.65 to 1.7 leading, capped at 68ch.
- **Do** keep every corner square (0px) and every control at least 44px tall.
- **Do** mirror even This week entries on desk so times sit in the outer margin, and lead with the time on a phone and in every search place.

### Don't:
- **Don't** use cards, panels, tinted surfaces, or shadows; entries are rules and columns.
- **Don't** use ember outside the search control, the lookup rule, focus outlines, and the active location or link underline.
- **Don't** set small text in ember at rest except This week chapter times, which are the action on that list. Ember at the location size is below the 4.5:1 reading floor.
- **Don't** add an eyebrow or kicker above the running head or headword.
- **Don't** give a second element display scale while the headword is set.
