---
version: 1
slug: "app-static-index-html"
primary_target: "app/static/index.html"
related_targets: []
---

# Surface: OpenJobJo app (app/static/index.html)

Scope: the whole single-page app. Mode: Operate.
Audience: Jordanian CS/IT students and fresh graduates sending their first cold applications.
Task: upload CV → review one AI-written email (with live anti-slop checker) → connect Gmail, choose recipients, send with a 10 s undo window.
Constraints: no JS build step; FastAPI serves one HTML file; English only; demo mode must work with no credentials.
Craft bar (user-chosen): Stripe Checkout/Dashboard forms and Vercel deploy-progress screens.

## Direction contract

THESIS: One calm three-step flow at checkout-grade craft, the category standard played straight. It refuses marketing heroes, gradient washes, card mosaics, emoji icons, and decorative chrome; the email itself is the centrepiece.

OWN-WORLD: Near-white ground, white panels with 1px neutral borders, near-black ink, a neutral grey scale, one blue accent for primary actions, focus and selection only. Green, amber and red appear only for check results and delivery state. Inter at a strict scale, tabular numerals for counts and times, 8px control radius, no shadows except overlays.

STORY: A first-time applicant sees three steps, drops a PDF, and lands on an email they can read as a company will receive it. The checker explains every flag in plain words. They pick a tone, fix what is flagged, connect Gmail, and watch each send land, with a 10-second chance to undo.

FIRST VIEWPORT: Top bar 56px: wordmark left; "Try with sample CV" and Gmail status right. Below, a centred 1040px column: stepper (1 Upload CV, 2 Review email, 3 Send) then the step panel. Step 1 panel: H1 "Upload your CV", one-line explanation, a large drop zone, a "Use a sample CV" link, a privacy line. The primary action sits bottom-right of the panel.

FORM: canon (the standing exit, taken by the user), seed: seed:c0d4b3e50fc761e0. Signature interaction: the live checker, where flagged phrases are highlighted in the preview while typing and the score and capacity bar update in place; on send, a deploy-log-style list of companies whose rows resolve one by one. Motion: 150–200 ms ease-out opacity/translate on step change and row arrival; none under reduced motion.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
