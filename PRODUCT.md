# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Jordanian computer-science and IT students looking for internships, and fresh
graduates looking for their first junior role. They have a PDF CV, a personal
Gmail account, and a list of local tech companies they would never have time to
email one by one. Most are applying for the first time and are unsure what a
good cold email sounds like.

## Product Purpose

OpenJobJo turns a CV into one honest application email and sends it, with the
CV attached, to a curated directory of Jordanian tech companies (or to a list
the user uploads). Success is a user going from "I have a CV" to "my
application is in 60 inboxes" in a few minutes, without sending anything they
would be embarrassed by.

## Positioning

The email is written only from facts in the user's own CV and checked in code,
not by prompt: invented skills, AI clichés, template leftovers and over-length
drafts are caught before anything is sent. The AI knows nothing about the
companies; each recipient gets the same reviewed email with their company name
filled in.

## Operating Context

- Three steps: upload CV → review and edit one email → connect Gmail and send.
- Sending goes out from the user's own Gmail (Google sign-in; App Password as an
  advanced fallback), one message per company, spaced out, with live progress.
- A demo mode runs the whole flow against a simulated outbox with a sample CV.
- Companies can opt out of receiving mail; opted-out addresses are never sent to.

## Capabilities and Constraints

- English only (UI and generated emails).
- Email tone: concise, warm, or formal; a rewrite keeps every CV fact.
- Anti-slop checker: a live, code-enforced quality report while the user edits.
- 10-second undo window before the first email leaves; optional copy to self.
- Single server process (in-memory jobs and rate limits); FastAPI + one static
  HTML page, no JS build step.
- Gmail OAuth uses the sensitive `gmail.send` scope; public launch needs Google
  app verification.

## Brand Commitments

- Name: OpenJobJo.
- Visual direction: the category standard, executed at full craft (chosen by the
  user over themed directions). Quality bar: Stripe Checkout/Dashboard forms and
  Vercel deploy-progress screens.

## Evidence on Hand

- `companies.sample.csv`: 61 fictional companies on `.example` domains (the real
  directory is supplied privately through `COMPANIES_CSV_PATH`).
- A generated sample CV (`/api/sandbox/sample-cv`) for demo mode.
- No testimonials, user counts, or response-rate statistics exist; do not invent
  them.

## Product Principles

1. Nothing is sent that the user has not read.
2. Every claim in the email traces back to the CV.
3. Plain, specific language over polished filler.
4. The fewest possible steps for someone applying for the first time.
5. Recipients' opt-outs and inboxes are respected by default.
