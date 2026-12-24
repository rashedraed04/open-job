---
name: OpenJobJo
description: One calm three-step flow from CV to sent application emails, at checkout-grade craft.
colors:
  ground: "#f6f7f9"
  panel: "#ffffff"
  subtle: "#f9fafb"
  well: "#eef0f3"
  line: "#e3e6ea"
  line-strong: "#cdd2d9"
  ink: "#0d1117"
  ink-2: "#3a414c"
  ink-3: "#5b6270"
  placeholder: "#6b7280"
  accent: "#1e55d9"
  accent-hover: "#1946b6"
  accent-soft: "#edf2fe"
  accent-line: "#b9ccf7"
  ok: "#137a3a"
  ok-soft: "#ecf8f0"
  warn: "#8f5400"
  warn-soft: "#fff6e0"
  warn-mark: "#fde8b4"
  bad: "#b42318"
  bad-soft: "#fef0ee"
  bad-mark: "#fbd7d2"
typography:
  headline:
    fontFamily: "Inter, ui-sans-serif, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "24px"
    fontWeight: 650
    lineHeight: 1.25
    letterSpacing: "-0.02em"
  title:
    fontFamily: "Inter, ui-sans-serif, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "18px"
    fontWeight: 650
    lineHeight: 1.3
    letterSpacing: "-0.015em"
  section:
    fontFamily: "Inter, ui-sans-serif, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "15px"
    fontWeight: 600
    lineHeight: 1.5
    letterSpacing: "-0.005em"
  email:
    fontFamily: "Inter, ui-sans-serif, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "15px"
    fontWeight: 400
    lineHeight: 1.65
    fontFeature: "\"cv05\", \"cv08\""
  body:
    fontFamily: "Inter, ui-sans-serif, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.5
    fontFeature: "\"cv05\", \"cv08\""
  label:
    fontFamily: "Inter, ui-sans-serif, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "13px"
    fontWeight: 500
    lineHeight: 1.5
  caption:
    fontFamily: "Inter, ui-sans-serif, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "12.5px"
    fontWeight: 400
    lineHeight: 1.45
    fontFeature: "\"tnum\""
rounded:
  tag: "4px"
  inner: "6px"
  control: "8px"
  inset: "10px"
  panel: "12px"
  pill: "999px"
spacing:
  xs: "8px"
  sm: "12px"
  md: "16px"
  lg: "24px"
  panel-inset: "32px"
  panel-inset-mobile: "18px"
components:
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.panel}"
    rounded: "{rounded.control}"
    padding: "0 14px"
    height: "36px"
  button-primary-hover:
    backgroundColor: "{colors.accent-hover}"
  button-primary-lg:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.panel}"
    rounded: "{rounded.control}"
    padding: "0 18px"
    height: "40px"
  button-secondary:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    padding: "0 14px"
    height: "36px"
  button-secondary-hover:
    backgroundColor: "{colors.subtle}"
  button-ghost:
    textColor: "{colors.ink-2}"
    rounded: "{rounded.control}"
    padding: "0 14px"
    height: "36px"
  button-ghost-hover:
    backgroundColor: "{colors.well}"
    textColor: "{colors.ink}"
  button-danger:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.bad}"
    rounded: "{rounded.control}"
    padding: "0 14px"
    height: "36px"
  button-danger-hover:
    backgroundColor: "{colors.bad-soft}"
  button-disabled:
    backgroundColor: "{colors.well}"
    rounded: "{rounded.control}"
  input:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    padding: "7px 12px"
    height: "36px"
  panel:
    backgroundColor: "{colors.panel}"
    rounded: "{rounded.panel}"
    padding: "{spacing.panel-inset}"
  segmented:
    backgroundColor: "{colors.well}"
    rounded: "{rounded.control}"
    padding: "3px"
  segmented-selected:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.ink}"
    rounded: "{rounded.inner}"
    height: "28px"
  verdict-ok:
    backgroundColor: "{colors.ok-soft}"
    textColor: "{colors.ok}"
    rounded: "{rounded.pill}"
    height: "24px"
  verdict-warn:
    backgroundColor: "{colors.warn-soft}"
    textColor: "{colors.warn}"
    rounded: "{rounded.pill}"
    height: "24px"
  verdict-bad:
    backgroundColor: "{colors.bad-soft}"
    textColor: "{colors.bad}"
    rounded: "{rounded.pill}"
    height: "24px"
  company-token:
    backgroundColor: "{colors.accent-soft}"
    textColor: "#173a8f"
    rounded: "{rounded.tag}"
    padding: "2px 5px"
  log-row:
    backgroundColor: "{colors.panel}"
    padding: "10px 14px"
  log-row-active:
    backgroundColor: "{colors.subtle}"
    textColor: "{colors.ink}"
---

# Design System: OpenJobJo

## Overview

**Creative North Star: "The Checkout Desk"**

A quiet, exact work surface in the lineage of payment checkouts and deploy dashboards: near-white ground, white panels drawn with one hairline, near-black ink, and a single blue that only ever means "act here" or "this is where you are". Nothing on the page is decorative except the ground itself, which carries one slow, neutral light-streak animation (Lightfall). The email being written is the centrepiece, and every other element (stepper, checker, recipient list, send log) exists to make that one email trustworthy before it leaves.

Density is moderate and form-like: one centred 1088px column, a three-step stepper, one panel per step, and on the review step a sticky 320px checker rail beside the composer. Colour beyond the neutrals is semantic, not expressive. Green, amber and red say only "passed / sent", "fix or consider", and "blocking / failed". Depth comes from borders and tonal fills; the only shadow in the system belongs to the modal dialog.

Motion is short and functional: views and log rows arrive with a 4px rise and fade over 200ms, controls change colour in 120ms, and the undo window is a draining ink bar. Changing theme is the one large movement: the new theme opens as a circle from the toggle and covers the page in 700ms. The one ambient motion is the Lightfall ground, which stays behind every panel. Under reduced motion all of it collapses to instant state changes and the drain bar disappears.

**Key Characteristics:**
- One blue accent, reserved for primary actions, focus, selection, links, current step and the `{company}` token.
- Semantic green / amber / red only for check results and delivery state.
- Hairline borders and tonal fills instead of shadows; shadow only on the dialog.
- Inter variable, self-hosted, strict 12.5–24px scale; tabular numerals for counts and times.
- 8px controls, 12px panels, one 32px panel inset (18px under 640px).
- The live checker marks phrases in the email as you type.

## Colors

A cool neutral grey scale carrying one saturated blue, with three semantic hues held in reserve for state.

### Primary
- **Checkout Blue** (accent): primary buttons, focus outlines and rings, caret, checked radios and checkboxes, the current step number, links, drag-over drop zone, selected send option, and the `{company}` placeholder.
- **Checkout Blue Pressed** (accent-hover): hover state of primary buttons only.
- **Blue Wash** (accent-soft): fills of the selected send option, the drag-over drop zone, and the `{company}` token.
- **Blue Hairline** (accent-line): resting link underline, ring around the `{company}` token, and the halo of the active checker mark.

### Semantic (state only)
- **Sent Green** (ok) on **Green Wash** (ok-soft): passed checks, sent rows, connected Gmail dot, healthy length meter, ok verdict.
- **Fix Amber** (warn) on **Amber Wash** (warn-soft), with **Amber Highlighter** (warn-mark): fix-and-consider findings, warn verdicts, the fill of "fix" marks in the editor.
- **Block Red** (bad) on **Red Wash** (bad-soft), with **Red Highlighter** (bad-mark): must-fix findings, failed deliveries, invalid inputs, the destructive "Stop sending" button and error alerts.

### Neutral
- **Ink** (ink): headings, body text, done-step dots, past stepper connectors, the undo drain bar and send progress fill.
- **Graphite** (ink-2): ledes, field labels, secondary copy.
- **Slate** (ink-3): hints, meta, timestamps, pending states. **Placeholder Grey** (placeholder) is for placeholders only.
- **Ground** (ground): the page behind panels. **Panel White** (panel): panels, inputs, top bar.
- **Subtle** (subtle): recessed areas inside panels: drop zone, mail header, side column on Send, active log row, row hover.
- **Well** (well): segmented-control track, meters' empty track, disabled buttons, neutral tags.
- **Hairline** (line) for every structural border and divider; **Strong Hairline** (line-strong) for input, secondary-button and stepper-connector strokes.

### Named Rules
**The One Blue Rule.** Blue means "act here", "you are here" or "this is the company slot". It never decorates, never fills a progress bar, never tints a heading.

**The Traffic Light Is Data Rule.** Green, amber and red appear only when a check result or a delivery state is being reported. Red is for blocking findings and failed sends; amber for fixes and suggestions; green for pass and sent. A brand moment in red or green is a bug.

## Typography

**Display Font:** none; the system has no display tier.
**Body Font:** Inter variable (400–700), self-hosted from `/static/fonts/inter-latin-var.woff2`, falling back to ui-sans-serif, Segoe UI, Roboto, Helvetica Neue, Arial.
**Label/Mono Font:** none distinct; labels and the `{company}` token use Inter.

**Character:** One neutral grotesque used at a tight, deliberate scale with the cv05/cv08 alternates on, so the interface reads like a well-made form, not a landing page.

### Hierarchy
- **Headline** (650, 24px, 1.25, -0.02em; 22px under 640px): the one H1 per step panel, balanced wrapping.
- **Title** (650, 18px, -0.015em): the send-run heading; the dialog heading uses the same voice at 17px.
- **Section** (600, 15px, -0.005em): H2s inside panels and the checker rail.
- **Email** (400, 15px, 1.65): the editor and the mail preview, capped at 76ch. The lede uses 15px/1.55 in Graphite, capped at 66ch.
- **Body** (400, 14px, 1.5): controls, buttons, general copy.
- **Label** (500, 13px): field labels, hints (400), alerts, toolbar, meta lines.
- **Caption** (400, 12.5px): emails, timestamps and statuses in lists, CV-source lines; tabular numerals.
- **Severity tag** (650, 11px, 0.02em): the inline MUST FIX / FIX / CONSIDER word that opens each checker issue, coloured red or amber.

### Named Rules
**The Tabular Count Rule.** Every count, score, word total, step number, elapsed time and log timestamp uses tabular numerals so live updates never jitter.

**The No Display Rule.** Nothing exceeds 24px. Hierarchy comes from weight (400 / 500 / 600 / 650) and tone, not size jumps.

## Layout

A single centred column, max 1088px, with 24px gutters (16px under 640px). A 56px sticky white top bar holds the wordmark left and the sample-CV action plus Gmail status pill right. Below it, a full-width stepper (24px numbered circles joined by 1px connectors that turn ink once passed), then one panel per step.

Panels share one inset: 32px horizontal, with head 28px top, body 24px/28px, and a footer row (16px vertical padding) behind a hairline divider that carries Back or a secondary link on the left and the primary action on the right. Under 640px the inset drops to 18px and the primary action takes the full width, ordered first.

The review step is a two-column grid (fluid composer + 320px checker rail, 20px gap, rail sticky at 76px). The send step splits the panel into a fluid column and a 340px Subtle summary column divided by a hairline. Both collapse to one column at 960px. Spacing steps are 8 / 12 / 16 / 24 / 32, with 4–6px used only for tight label-to-field gaps.

## Elevation & Depth

Flat by construction. Surfaces separate by a 1px Hairline and by tone (Ground behind White panels, Subtle and Well recessed inside them). Focus is an outline or a 3px translucent blue ring, never a lift.

### Shadow Vocabulary
- **Dialog lift** (`box-shadow: 0 24px 48px -12px rgba(13,17,23,0.22), 0 4px 12px rgba(13,17,23,0.08)`): the modal sheet only, over a 36% ink backdrop.
- **Focus ring** (`box-shadow: 0 0 0 3px rgba(30,85,217,0.2)`): focused inputs, editor, buttons, drop zone, segmented options. This is a ring, not elevation.

### Named Rules
**The Only The Dialog Floats Rule.** No panel, card, menu or button carries a drop shadow. If something needs to sit above the page it is a dialog; otherwise it is a bordered surface.

## Shapes

Soft, small, consistent corners. Controls (buttons, inputs, selects, editor, mail preview, alerts, segmented track) are 8px. Panels and the dialog are 12px. Containers nested inside a panel (drop zone, file row, details disclosure, send options, send log, undo box) sit between at 10px. Segment thumbs, checker issues and file badges are 6px; tags, the `{company}` token, meters and highlight marks are 3–4px. Pills (Gmail status, verdict badge, step buttons) are fully round. Every edge is a 1px solid line except the empty drop zone, which is dashed until a file is dragged over it. Icons are 16px outline strokes at 1.6 weight, round caps and joins, inline SVG.

## Components

### Buttons
Quiet, compact, decisive.
- **Shape:** gently rounded (8px), 36px tall, 14px/500; the step-advancing action is the 40px large size at 15px.
- **Primary:** Checkout Blue fill, white text; one per panel, bottom-right of the footer, trailing arrow icon.
- **Secondary:** White with a Strong Hairline stroke and Ink text; Subtle fill on hover.
- **Ghost:** transparent, Graphite text; Well fill on hover. Used for Back and top-bar actions.
- **Danger:** White with a pale red stroke and Block Red text; Red Wash on hover. Reserved for Stop sending.
- **Hover / Focus:** 120ms colour transitions; focus replaces the outline with the blue ring and a blue border. Disabled is a Well slab with muted grey text, and the footer states the reason beside it.
- **Links:** Checkout Blue, 500 weight, 1px underline in Blue Hairline that darkens to the text colour on hover; a quiet variant uses Graphite on Strong Hairline.

### Chips
- **Verdict badge:** 24px pill, 12px/600, semantic wash with its matching ink ("1 must fix").
- **Gmail status pill:** 32px white pill with a 7px dot, grey when disconnected and Sent Green when connected.
- **Tag:** 18px, 4px radius, Well fill, 11px/600 Graphite.

### Cards / Containers
- **Corner Style:** 12px panels; 10px nested containers.
- **Background:** Panel White on Ground; recessed regions in Subtle.
- **Shadow Strategy:** none (see Elevation & Depth).
- **Border:** 1px Hairline.
- **Internal Padding:** 32px desktop, 18px under 640px.

### Inputs / Fields
- **Style:** White, 1px Strong Hairline, 8px radius, 36px min height, 7px 12px padding; label above at 13px/500 Graphite with 6px gap; hint below at 13px Slate. Inputs grow to 16px text under 640px to stop iOS zoom.
- **Focus:** border turns Checkout Blue with the 3px blue ring; caret is blue.
- **Error / Warning:** invalid fields take a Block Red border; warned fields an amber border.
- **Segmented control:** Well track with 3px padding; the selected option is a white 6px thumb with a Strong Hairline stroke.
- **Choice list:** stacked bordered rows with native radios in accent colour; the checked row fills with Blue Wash.

### Navigation
- **Stepper:** numbered 24px circles. Upcoming: white with Strong Hairline and Slate numeral. Current: Checkout Blue fill, white numeral, Ink label. Done: Ink fill with a white check. Connectors are 1px Strong Hairline, Ink once passed. Under 640px only the current step keeps its label.

### Live Checker (signature)
The composer layers a transparent highlight surface under the textarea so marks track the text exactly while typing.
- **Must fix** (block): Red Highlighter fill with a 2px Block Red underline.
- **Fix** (error): Amber Highlighter fill with a 2px Fix Amber underline.
- **Consider** (warn): no fill, a 2px dotted amber underline offset 4px.
- **Company slot:** Blue Wash fill inside a 1px Blue Hairline ring; the same treatment marks the company name in the preview.
- **Active mark:** adds a 2px Blue Hairline halo when the caret sits in it, and a one-line caret hint below the editor explains it.
- **Rail:** a verdict badge, a tabular score line, and a hairline-divided list of checks with pass / warn / fail outline icons; each issue is a clickable row that jumps to its mark. A 4px meter under the editor fills green, amber or red by length.

### Send Log (signature)
A deploy-log list, one 10px-radius bordered block of hairline rows: 18px status mark, name and address, right-aligned tabular status and time. Pending rows are a hollow grey dot in Graphite text, the active row sits on Subtle with Ink status, sent rows take a green check, failed rows a red cross with the error in Block Red. Rows resolve with a 200ms rise. Above the log, a tabular tally line and a 4px Ink progress bar.

### Undo Window
A Subtle 10px box with the countdown copy and an Undo action, underscored by a 3px Ink bar that drains linearly to zero over the undo period. Hidden entirely under reduced motion, where the copy carries the countdown alone.

### Dialog
White 12px sheet, max 440px, 24px padding, the system's only shadow, entering with a 6px rise over 200ms.

## Do's and Don'ts

### Do:
- **Do** keep the accent to primary actions, focus, selection, links, the current step and the `{company}` token.
- **Do** use red only for blocking findings and failed deliveries, amber for fixes and suggestions, green for pass and sent.
- **Do** separate surfaces with a 1px Hairline and tonal fills; reserve shadow for the dialog.
- **Do** use 8px radius on controls and 12px on panels, with 10px for containers nested in a panel.
- **Do** keep one 32px panel inset (18px under 640px) and put the single primary action at the panel's bottom-right.
- **Do** set every count, score and time in tabular numerals.
- **Do** animate with 120ms colour changes and 180–200ms rise-and-fade arrivals on cubic-bezier(0.16, 1, 0.3, 1), and remove all motion (including the drain bar) under reduced motion.
- **Do** draw icons as 16px inline SVG outlines at 1.6 stroke.
- **Do** keep the Lightfall ground neutral (black streaks in light mode, white streaks with a slate glow in dark mode) and give any text that sits directly on it a solid Ground patch. Tune it only in `LOOK` in `app/static/lightfall.js`.

### Don't:
- **Don't** use blue for progress fills, headings or decoration; progress and the undo drain are Ink.
- **Don't** put green, amber or red on anything that is not reporting a check or delivery state.
- **Don't** add drop shadows to panels, cards, menus or buttons.
- **Don't** set type above 24px or introduce a second typeface.
- **Don't** add a second animated or decorative layer, or let the ground show through a panel.
- **Don't** use gradients, emoji icons, or marketing-style hero blocks.
- **Don't** add section labels above headings; the only uppercase small text is the checker's inline severity tag.
