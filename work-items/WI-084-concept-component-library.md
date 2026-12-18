# WI-084: Concept component library, deck images and the Estimate link
**Status:** written 2026-12-18 as the justified follow-on that WI-083 requires for its Phase 3. It is **not
scheduled**. It is revisited after WI-083's button has been used on about five deals, so each piece below can be
kept or dropped on evidence. No code is authorized by this file.
**Phase:** 2 (Q2 2027 at the earliest)   **Type:** APP_CODE   **Size:** M to L, split into the pieces below (each S
or M, each its own PR)
**Blocked by:** WI-083 Phase 2 live and used; the decisions in [Open questions](#open-questions)   **Blocks:**
nothing

## Why
WI-083 puts the deck, its due date and its "sent" date on the deal. It still leaves three things outside
ERPNext:
- **Components are re-described from scratch for every deal.** The December 2026 festival deck described seven
  components, each in three build levels, in free text on slides. Nothing ties "Rain Curtain, Level 2" to what it
  costs.
- **The customer's pick lives only in an email or a call.** The Opportunity cannot say which concepts and levels
  were chosen, so the Estimate that prices them starts empty.
- **Images are placed by hand.** The Slides API cannot read Drive images directly (see the native-first check),
  so even a button cannot insert them without a decision about public URLs.

## Native-first check
- **The component library.** Three native candidates were looked at:
  - **Item:** an Item with variants per level was considered and rejected. A concept component is not a SKU.
    It would land in the Item master the SKU and naming work (WI-070) is cleaning. Estimate lines carry no Item
    link anyway (`Estimate Line` and `Estimate Template Line` are description, cost code and cost type), so an
    Item would not reach the Estimate.
  - **Estimate Template:** this app's Estimate Template is the right home for **cost**. One template per
    component level ("Rain Curtain: Level 2") reuses the existing phase and line shape. Those templates leave
    `value_stream` blank: `refuse_second_stream_template` allows only one enabled template per value stream, and
    the stream templates keep that job.
  - **New record:** what Estimate Template lacks is the **customer-facing** side: a category, a description,
    reference photos and a short text per level. That justifies one small new doctype, **Concept Component**,
    which links its three levels to Estimate Templates rather than duplicating lines.
- **The concept image list on the Opportunity.** WI-083 Phase 1 already records "what was shown" natively, by
  folder: the chosen images sit in *Customer Presentations/Component* and *Customer Presentations/Big Picture*,
  and Drive keeps them.

  An ERPNext child table that mirrors the folder, where ticking a box moves the file, duplicates that and adds a
  two-way sync to keep right. It is justified only if a portal page or a report needs the list inside ERPNext.
  Until one does, the folder is the record. Piece C is therefore **conditional**.
- **The chosen-concepts table.** No native field records a customer's pick at Opportunity stage. ERPNext's
  `Opportunity Item` table is item-and-quantity only, so it cannot hold a concept, a level and a note. A child
  table on the Opportunity is the smallest record. Justified.
- **Seeding the Estimate.** The Estimate already links to the Opportunity (`Estimate.opportunity`, and Create >
  Estimate on the form). Today the value stream templates give it only its phases (`estimating/rules.py`,
  `stream_phases`) and the editor's line suggestions (`line_suggestions`). Nothing copies template lines into an
  Estimate. Seeding from the picks therefore adds one function: put the picked component-level templates' lines
  into a new draft Estimate, under the phases the ticked streams already give. It is small, but it is new code.
  Justified, because the alternative is re-keying every picked line by hand.
- **Images in the deck.** Slides `CreateImageRequest.url` must be publicly accessible (Google's reference, read
  2026-12-18). The guide says private images must first be made public, for example through Cloud Storage
  signed URLs. There are two routes, both outside today's setup:
  - **(a)** give each image an "anyone with the link" share for the seconds the insert takes, then remove it;
  - **(b)** a Cloud Storage bucket the service account writes to, with 15-minute signed URLs.

  Route (a) briefly exposes customer concept images, and it fails outright if the Customer Accounts drive
  forbids link sharing. Route (b) adds a Google Cloud resource the operations manager owns. Until one is chosen,
  the Account Executive inserts images in the Slides editor (*Insert → Image → Drive*), which works natively.
- **The portal page.** The customer account (`portals/`, C1) exists, but nothing is shared with customers through
  it yet. A deck page there waits for the portal's opening gate (the operations manager's preconditions on the
  portal Task). Optional.

## Pieces
| Piece | What | Size | Condition |
|---|---|---|---|
| A | **Concept Component** doctype: name, category (Select, editable list), description, reference photos (Attach Image, several), and Level 1/2/3 rows each with a short description and a Link to an Estimate Template | S | Five deals in, the same components recur |
| B | **Chosen concepts** child table on the Opportunity: concept or component (Link Concept Component), level (1-3), kind (Component or Big Picture), a note. Filled by the Account Executive after the customer picks. A "Create Estimate from picks" button makes a draft Estimate (accuracy Class 4) holding the picked levels' template lines, under the phases its value streams give | M | A |
| C | **Concept image list** on the Opportunity mirroring *Concept Images*, with Type and "Include in deck", where ticking moves the file | M | Only if a portal page or report needs it (see above) |
| D | **Image insertion** into the deck from *Customer Presentations/Component* and */Big Picture*, by route (a) or (b) | S to M | The operations manager picks a route |
| E | **Portal page**: the customer views the deck and marks a concept | M | The portal is open to customers |

## Preconditions
- WI-083 Phase 2 live and used on about five deals, with the decks in their folders.
- The CEO and the sales lead agree on the first ten or so components and their three levels.
- For Piece B: an estimator defines one Estimate Template per component level.
- For Piece D: the operations manager's choice of image route, and for route (b) these Google Cloud clicks by the operations manager:
  - a bucket;
  - the service account granted object create, read and delete on that bucket only;
  - a lifecycle rule deleting objects after one day.

## Acceptance criteria (per piece, written now so they are not invented later)
- **A:** `SELECT COUNT(*) FROM \`tabConcept Component\`` ≥ 10, and every row has three levels each linked to an
  enabled Estimate Template.
- **B:** on TEST, an Opportunity with two picks makes one draft Estimate with `opportunity` set and
  `accuracy_class` Class 4. Its lines are exactly the two picked templates' lines: same descriptions, cost codes,
  quantities and unit costs, each under its own phase number.
- **C:** ticking an image moves the Drive file into the matching subfolder within one request. Unticking moves it
  back. The Drive Sync Log records both.
- **D:** the deck created for an Opportunity with three images in *Component* shows those three images on the
  Section 1 slide. Afterwards no image file is shared outside the domain (route a), or no object remains in the
  bucket after a day (route b).
- **E:** a customer signed in to `/my-account` sees only their own deals' decks and can mark one concept. The
  mark lands on the Opportunity as a CRM Note.

## Rollback
Each piece is its own PR:
- A and B: hide the doctype's workspace link and the Opportunity table; records stay.
- C: stop the move code; files stay where they are.
- D: clear the setting that names the route; decks are still created, without images.
- E: unpublish the portal page.

## Explicitly NOT in this work item
- Anything WI-083 covers: the button, the due date, the reminder, the Process Document step and the SOP.
- Pricing logic inside the Concept Component itself. Cost stays in Estimate Templates.
- AI-generated concept images, or calling an image model from ERPNext.
- Making any piece required on an Opportunity.

## Open questions
To be answered when this item is picked up, not now:
1. Is a component library worth keeping after five decks?
2. Image route (a) or (b)?
3. Does any report or portal page need the image list inside ERPNext (Piece C)?
4. Which estimator owns the Estimate Templates per component level?
