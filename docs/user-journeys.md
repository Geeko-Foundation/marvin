# User journeys

How each role moves through Marvin, from first sign-in to the last payment. Diagrams are
[Mermaid](https://mermaid.js.org/), which GitHub and most Markdown viewers render.

Sources: `PRD.md` (§3 roles, §6 state machine, §7 features, §9.2 permissions, §11 notifications),
`tsp/services/state_machine.py`, `tsp/urls.py`, `payments/urls.py`, `chat/urls.py`,
`chat/SETUP.md`. Where this file and the code disagree, the code wins.

## Contents

1. [Who is who](#1-who-is-who)
2. [Everyone: signing in and your profile](#2-everyone-signing-in-and-your-profile)
3. [The request lifecycle](#3-the-request-lifecycle)
4. [Requester](#4-requester)
5. [Event organiser](#5-event-organiser)
6. [TSP Committee](#6-tsp-committee)
7. [Finance](#7-finance)
8. [Accommodation: organiser, hotel and travellers](#8-accommodation-organiser-hotel-and-travellers)
9. [Search, reports and the audit log](#9-search-reports-and-the-audit-log)
10. [Who hears about what](#10-who-hears-about-what)
11. [Background jobs and webhooks](#11-background-jobs-and-webhooks)

---

## 1. Who is who

| Role | How you get it | Two-step sign-in |
|---|---|---|
| **Requester** | Automatic on sign-up | Required |
| **Event organiser** | Named on one event by the committee; lasts until 90 days after the event ends | Required |
| **TSP Committee** | Django group, set in the Django admin | Required |
| **Finance** | Django group, set in admin | Required |
| **Hotel** (outside party) | Receives an emailed link; no account | n/a |

Superusers and staff accounts need two-step sign-in too. People can hold several roles. The one hard rule across roles: **nobody pays their own request**.

```mermaid
flowchart LR
    R([Requester]):::req -->|submits request| Q{{Reviewers}}
    Q --- O([Organiser<br/>one event]):::org
    Q --- C([Committee]):::com
    O -->|approve / reject<br/>within budget| R
    C -->|approve / reject<br/>may exceed budget| R
    R -->|accepts, reports costs,<br/>submits for payment| F([Finance]):::fin
    F -->|pays via Wise,<br/>CSV or manual| R
    C -.->|creates events,<br/>names organisers| O
    F -.->|sets event budgets| C
    classDef req fill:#e8f1ff,stroke:#2b6cb0
    classDef org fill:#fff4e0,stroke:#c77700
    classDef com fill:#efe6ff,stroke:#6b46c1
    classDef fin fill:#e3f6ea,stroke:#2f855a
```

---

## 2. Everyone: signing in and your profile

These steps apply to every role, so the role sections below don't repeat them.

```mermaid
flowchart TD
    L[/login/<br/>one page for the app and the admin/] --> RL{Locked out?}
    RL -->|yes| W[Wait 15 minutes]
    RL -->|no| OK[Password accepted]
    OK --> NEED{Two-step sign-in}
    NEED -->|has an authenticator| V[Enter the 6-digit code<br/>or a backup code]
    NEED -->|none yet| S[Set up: scan QR code,<br/>confirm a code, save backup codes]
    V --> D([Dashboard])
    S --> D
    L -.->|forgot password| P[Reset link by email]
    P --> L
```

**Sign-in limits.** Failed sign-ins are counted per account and address, and the counts are
shared by all workers in production. Ten failures from one address lock that address for 15 minutes.
If an account takes 100 failures across addresses, any address that has already failed once is locked,
but the owner's own clean address can still try. Made-up usernames are not counted.

**Two-step sign-in** (`/profile/two-step/...`): authenticator app (TOTP) plus backup codes.
Everyone needs it, and it can't be turned off from the profile page.
Setting it up is allowed even if onboarding is unfinished, so nobody gets bounced between the two.

**Profile** (`/profile/`):

| Task | How it works |
|---|---|
| Personal details | Edited on the page |
| Change email | A link goes to the **new** address. After it is confirmed, the old address gets a notice, so the owner learns if it wasn't them |
| Change password | Only through an emailed link, so someone at an unlocked screen can't lock the owner out |
| Payout account | Shows Wise status (recipient ID, verification date), never bank numbers. "Change bank details" emails a link to confirm; finance then deletes the old account, and the new one needs the current password and an authenticator code (5 tries per day) |
| Notifications | Opt in to browser push, and mute individual kinds of alert (see [section 10](#10-who-hears-about-what)). Each person sees only the kinds that apply to their roles |

**Admin.** The Django admin at `/admin/` is where groups, organisers and other raw data are managed.
`/admin/login/` redirects to the normal sign-in page.

---

## 3. The request lifecycle

This is the spine every role hangs off. Transitions are defined in
`tsp/services/state_machine.py`; each one writes the request history and the audit log, and
sends notifications.

```mermaid
stateDiagram-v2
    [*] --> draft: Requester creates
    draft --> submitted: Requester submits
    submitted --> approved: Committee or organiser approves
    submitted --> rejected: Committee or organiser rejects (notes required)
    approved --> accepted: Requester accepts
    approved --> submitted: Requester changes amounts
    accepted --> submitted: Requester changes amounts
    accepted --> submitted_for_payment: Requester submits claim
    submitted_for_payment --> accepted: Requester takes it back<br/>(before finance starts paying)
    submitted_for_payment --> paid: Finance pays
    paid --> submitted_for_payment: Wise payment returned (system)
    draft --> cancelled
    submitted --> cancelled
    approved --> cancelled
    accepted --> cancelled
    submitted_for_payment --> cancelled: refused while a payment is in progress
    rejected --> [*]
    paid --> [*]
    cancelled --> [*]
```

| State | Whose turn | What they do |
|---|---|---|
| `draft` | Requester | Finish and submit |
| `submitted` | Committee / organiser | Review |
| `approved` | Requester | Accept (or change amounts, which sends it back to review) |
| `accepted` | Requester | Add actual costs and documents, optionally ask for an advance, sign the agreement, submit for payment |
| `submitted_for_payment` | Finance | Pay |
| `paid`, `rejected`, `cancelled` | nobody | Finished |

---

## 4. Requester

**Goal:** get travel costs for a talk or conference reimbursed, and always know where the request is.

### 4.1 Joining

```mermaid
flowchart TD
    A[/signup/<br/>username, email, password/] --> B[Click emailed activation link]
    B --> C[Profile<br/>name, phone, country]
    C --> D[Wise banking<br/>method, details, postal address]
    D --> E[Seven-step Wise verification<br/>with progress view]
    E --> F[Completion page]
    F --> G([Dashboard])
    D -. staff and superusers only .-> S[Skip banking, finish later from profile]
    S --> G
```

- Bank numbers are held in the session only and sent to Wise; Marvin keeps just the Wise recipient ID.
- If the person leaves half-way, the onboarding middleware sends them back to the right step.
- With `USE_WISE=false`, sign-up ends after the profile step.

### 4.2 Getting reimbursed

```mermaid
flowchart TD
    N[New request<br/>/requests/new/] --> N1[Pick open event, talk details,<br/>expense lines, any currency]
    N1 --> SUB[Submit for review]
    SUB --> WAIT{{Waiting for<br/>committee or organiser}}
    WAIT -->|rejected| REJ([Read the notes. End.])
    WAIT -->|approved| APP[Approved per line]
    APP --> ACC[Accept<br/>with required confirmations]
    APP -->|change amounts| WAIT
    ACC -->|advance was allowed| ADV[Ask finance for an advance<br/>before the event]
    ADV --> EVT
    ACC --> EVT[Attend the event]
    EVT --> ACT[Enter actual costs per line<br/>and add receipts and invoices<br/>/requests/id/actuals/]
    ACT --> SIGN[Sign the agreement in Marvin<br/>with an authenticator code]
    SIGN --> PAY[Submit for payment<br/>before the claim deadline]
    PAY -->|spot a mistake,<br/>finance not started| ACC
    PAY --> DONE([Paid. Any advance is deducted;<br/>amounts owed back are settled by finance])
```

### 4.3 Before "Submit for payment" works

The button is refused unless all of these hold:

- a receipt and an invoice are uploaded;
- the agreement is signed, which comes after the uploads because it contains the receipts, and waits
  until every receipt has its total and currency. Changing the costs or the receipts later means
  signing again;
- every approved line has an **actual cost** reported;
- the event has started, or the committee has allowed an early claim;
- the claim window is still open (`reimbursements_open_until`, or 30 days after the event);
- no advance payment is still on its way. Wait until the advance has arrived.

Finance pays the **lesser of the approved and the actual amount** for each line. Someone approved for
600 who spends 400 is paid 400. If the approved and actual amounts are in different currencies, the
approved amount stands and finance sees a flag.

### 4.4 Advances and refunds

```mermaid
flowchart TD
    A[Committee approves and allows an advance<br/>never more than the approved amount<br/>in that currency] --> B[Requester accepts]
    B --> C[Requester asks for the advance<br/>/requests/id/advance/]
    C --> D[Finance is notified and<br/>pays it as a separate payment]
    D --> E[Event, actual costs, documents]
    E --> F[Submit for payment]
    F --> G{Advance vs. final amount}
    G -->|costs exceed advance| H[Finance pays the difference]
    G -->|advance covers the costs| I[Finance closes the request<br/>action: close]
    G -->|advance exceeds costs| J[Requester owes the difference back]
    X[Request cancelled or rejected<br/>after the advance was paid] --> K[Whole advance is owed back]
    J --> R[Finance records the refund<br/>action: refund]
    K --> R
    R --> N([Requester may file new requests again])
```

**A requester who owes money back cannot start or submit a new request.** `Request new` sends them
to the old request with a message, until finance records the refund. Another finance member has to
do it if the requester is also in Finance.

### 4.5 Other things a requester should know

- **Claim deadline:** the event's `reimbursements_open_until`, or 30 days after it ends
  (`REIMBURSEMENT_WINDOW_DAYS`). Reminder emails go out 14, 7 and 1 days before.
- **Check account** on the request form confirms the Wise recipient still exists and recreates it
  if not. Replacing an account that Wise has dropped needs the current password and an authenticator code.
- **Print Form** (`/requests/<id>/form/`) is a copy to print. The agreement itself is signed in Marvin.
- **Comments:** a public thread with reviewers. Internal notes are never shown to the requester.
- **Cancel** is available until finance has started a payment.
- **Propose an event** that is not yet listed (Events, then New). A proposal asks for the dates and a
  suggested budget, and stays closed to requests until the committee sets the budget and opens it. See
  [section 6](#6-tsp-committee).
- **Requests can only be filed for events that are open:** the committee's "accepting requests" switch
  is on, the event hasn't ended, and `requests_open_until` hasn't passed.
- **Search** finds your own requests; typing a reference such as `TSP643` jumps straight to one.

### 4.6 After approval: finding a hotel

Once a request is approved (or beyond), the requester counts as a *traveller* for that event.
When the organiser opens the group chat they are added automatically and see **Stay & chat** in
the left navigation. See [section 8](#8-accommodation-organiser-hotel-and-travellers).

---

## 5. Event organiser

**Goal:** look after the travellers for one event, within its budget.

An organiser is a normal user the committee has named on an event. The extra rights apply to
that event only, and end 90 days after it finishes.

```mermaid
flowchart TD
    A[Committee names you organiser] --> B[Event shows in your dashboard<br/>Organiser section]
    B --> C[Notification: new request submitted]
    C --> D[Open request]
    D --> E{Decision}
    E -->|approve| F[Set approved amount per line<br/>starts from the event's share %]
    E -->|reject| G[Reject with notes]
    F --> H{Over the event budget?}
    H -->|no| I([Approved. Requester notified])
    H -->|yes| J[Refused: only the committee can override]
    D --> K[Internal notes<br/>requester never sees them]
    B --> L[Accommodation for the event]
    L --> M([Section 8])
```

What organisers cannot do: go over budget, create or edit events, touch payments, or view the
reports and audit log.

---

## 6. TSP Committee

**Goal:** decide who gets support and how much, keep spending inside budgets, and keep the event
list and organisers current.

```mermaid
flowchart TD
    D([Dashboard: Committee section]) --> Q[Review queue]
    D --> EV[Events from the last 90 days<br/>requests and money against budget]
    Q --> ONE[Review one request]
    Q --> BATCH[Batch review<br/>/requests/batch/]
    ONE --> AMT[Set approved amounts<br/>and optionally allow an advance]
    BATCH --> AMT
    AMT --> OVER{Exceeds event budget?}
    OVER -->|no| OK([Approved])
    OVER -->|yes, deliberately| FORCE[Override. The overage is<br/>written into the history]
    FORCE --> OK
    ONE --> REJ[Reject. Notes required]
    EV --> EDIT[Create / edit / delete event<br/>delete only if nobody applied]
    EDIT --> ORG[Assign organisers, set share of costs]
    EDIT --> OPEN[Open a proposed event]
    D --> REP[Reports + CSV export]
    D --> AUD[Audit log]
```

Also: the committee can cancel requests (not while a payment is in progress), read internal notes,
and is told when a requester accepts. Committee members who are also in Finance can set event
budgets themselves. A committee member can file a request of their own like any requester, but there
is no filing on someone else's behalf.

### 6.1 Events: proposing, opening and closing

```mermaid
flowchart TD
    P[Anyone proposes an event<br/>dates, place, suggested budget] --> Q[Shown in the committee's<br/>proposed events panel<br/>closed to requests]
    C[Committee creates an event directly] --> E
    Q --> E[Committee reviews:<br/>share of costs, organisers, extra categories]
    E --> B[Finance sets the budget<br/>a person in both groups can do both]
    B --> O[Event opened:<br/>accepting requests]
    O --> W{Closes when}
    W -->|committee switches it off| X([Closed to new requests])
    W -->|requests_open_until passes| X
    W -->|event ends| X
    O --> RW[Claims open until<br/>reimbursements_open_until<br/>or 30 days after the event]
```

Delete is only offered while nobody has applied. Organisers named on the event can approve its requests
until 90 days after it ends.

---

## 7. Finance

**Goal:** pay approved requests correctly and know whether the money will last.

```mermaid
flowchart TD
    D([Dashboard: Finance section]) --> BAL[Wise balance vs. what<br/>upcoming events still need]
    D --> QUE[Payment queue<br/>/payments/]
    D --> BUD[Set event budgets]
    QUE --> PICK{How to pay}
    PICK -->|one request| SINGLE[Wise API<br/>quote + transfer]
    PICK -->|many| BATCH[Wise batch<br/>one per currency]
    PICK -->|offline| CSV[Wise CSV export]
    PICK -->|paid elsewhere| MAN[Manual: record the payment]
    SINGLE --> WISE[Approve funding inside Wise]
    BATCH --> WISE
    WISE --> HOOK[Wise webhook updates status]
    HOOK -->|delivered| PAID([Request becomes paid.<br/>Requester notified])
    HOOK -->|returned| BACK[Request goes back<br/>into the queue]
    BACK --> QUE
    CSV --> PAID
    MAN --> PAID
    PAID --> SET{Advance was paid?}
    SET -->|yes| SETTLE[Settle any amount owed back<br/>/requests/id/settle/]
```

**Advances.** When a requester asks for their advance, finance is told and pays it as its own payment before the
event. Once the final claim arrives, finance sees what is still to pay after the advance:

- costs exceed the advance: pay the difference;
- the advance covers everything: press **close**, which marks the request paid with a note;
- the advance was more than the costs, or the request was cancelled or rejected after the advance was
  paid: the requester owes it back. Finance records the **refund** once it has arrived, which lets
  the requester file new requests again. Nothing can be settled on a request with nothing to settle.

Rules to remember:

- A finance user can **never** pay or settle their own request; another finance user must.
- Finance pays the lesser of the approved and actual amount for each line.
- Personal-token Wise accounts cannot fund through the API, so funding is approved in Wise itself.
- Payments go out in the requester's payout currency. Exchange rates are guidance; Wise's quote decides the amount.
- Finance can cancel a request only while it is waiting for payment, and not while a payment is in progress.
- Finance reads internal notes, the reports and the audit log.

---

## 8. Accommodation: organiser, hotel and travellers

**Goal:** let travellers stay in the same hotel, if they want to. Marvin asks hotels for rooms and
a courtesy hold of about 72 hours, then opens a group chat. **Marvin never books or pays**;
travellers book directly.

```mermaid
sequenceDiagram
    autonumber
    actor Org as Organiser / Committee
    participant M as Marvin
    actor H as Hotel (no login)
    actor T as Travellers
    Org->>M: Add hotels (name, URL, contact email, mark meets policy)
    Org->>M: Send availability email
    M->>H: Email with 3 links: available, available with changes, not available
    alt Hotel replies via the links
        H->>M: Rates, rooms offered, hold until, terms
    else Hotel replies by plain email
        H->>Org: Reply-To goes to organiser
        Org->>M: Enter their reply
    end
    M-->>Org: Toast: a hotel replied
    Org->>M: Open group chat (needs at least one policy hotel)
    M->>T: Travellers with an approved or later request are added
    T->>M: Read offers, chat, vote for a hotel or "elsewhere"
    M-->>T: Warnings 24h and 6h before a hold ends
    T->>H: Book directly with the hotel
    Org->>M: Close the group chat (log is kept)
```

### 8.1 Hotel status

```mermaid
stateDiagram-v2
    [*] --> draft: Organiser adds hotel
    draft --> sent: Availability email sent
    sent --> held: Rooms available
    sent --> countered: Available with changes
    sent --> declined: Not available
    sent --> no_reply: No answer 48h after a reminder
    held --> expired: Hold time passes
    countered --> expired: Hold time passes
    declined --> [*]
    no_reply --> [*]
    expired --> [*]
```

Timing (`manage.py lodging_housekeeping`, run hourly by `marvin-housekeeping.timer`): a quiet hotel
gets one reminder after 48 hours and is marked "no reply" 48 hours later. Hotel links expire after 14 days.

### 8.2 What each person sees

| Person | Where | What they do |
|---|---|---|
| Organiser / committee | Events, then **Accommodation** on an event | Add hotels, send emails, enter replies, remove hotels, open and close the chat, refresh hotel pictures |
| Traveller | Left nav **Stay & chat**, or their request page | Read offers, chat, vote, leave and rejoin |
| Hotel | Emailed link `/hotel/<token>/` | Answer once with rates and a hold time, or decline |

A traveller can leave the group (their vote is removed) and rejoin later from their request page.

---

## 9. Search, reports and the audit log

```mermaid
flowchart LR
    S[/search/] --> Q{Who is searching?}
    Q -->|requester or organiser| Own[Own requests only,<br/>plus all events]
    Q -->|committee or finance| All[Every request and event]
    Q -->|staff account| Users[Also users]
    S -.->|"TSP643, #643 or 643"| J[Jumps straight to that request]
    R[/reports/<br/>committee and finance/] --> F[Filter by date, status, name]
    F --> T[Totals grouped per currency:<br/>approved and paid]
    T --> CSV[CSV export]
    A[/audit-log/<br/>committee and finance/] --> AS[Search by action, target,<br/>detail or user]
```

- **Reports** list requests with their approved and paid totals. Totals are one figure per currency, never
  added across currencies. `?format=csv` downloads the filtered list.
- **Audit log** is append-only and shows who did what and when, such as state changes, payments, events
  proposed, hotels added and rooms closed. It can be read by committee and finance and not edited.
- Requesters and organisers see none of this beyond their own requests.

---

## 10. Who hears about what

| Event | Requester | Organiser | Committee | Finance |
|---|:-:|:-:|:-:|:-:|
| Request submitted for review | | ✓ | ✓ | |
| Approved / rejected | ✓ | | | |
| Request accepted | | | ✓ | |
| Ready for payment | | | | ✓ |
| Paid | ✓ | | | |
| Cancelled | ✓ | | ✓ | |
| New comment | ✓ | | ✓ | |
| New internal note | never | ✓ | ✓ | ✓ |
| Claim deadline in 14, 7, 1 days | ✓ | | | |
| Hotel replied, hold ending (chat toasts) | travellers | ✓ | ✓ | |

Email always; browser push if the user opted in. Each kind can be muted from the profile page,
except things like a returned payment, which are always sent.

---

## 11. Background jobs and webhooks

Things that happen without anyone clicking.

| What | When | Effect |
|---|---|---|
| `manage.py lodging_housekeeping` | Hourly (`marvin-housekeeping.timer`) | Reminds quiet hotels, marks "no reply", warns rooms 24h and 6h before a hold ends, marks holds expired, fetches missing hotel pictures, deletes chat messages once claims for the event have closed and everything is paid |
| `manage.py clean_sessions` | Hourly, from `marvin-housekeeping.service` | Deletes ended sessions, and bank details left by a set-up nobody finished |
| `manage.py send_claim_reminders` | Hourly, from `marvin-housekeeping.service` | Emails requesters 14, 7 and 1 days before their claim deadline (`--dry-run`, `--days`) |
| `manage.py fetch_exchange_rates` | Scheduled | Stores daily reference rates (ECB via Frankfurter). Guidance only; Wise's quote decides what is paid |
| Wise webhook `/payments/webhooks/wise/` | When Wise changes a transfer's state | Signature-checked. Updates payment status; a returned payment puts the request back in the payment queue |
| Queue visits | When finance opens the queue | Refreshes the status of a few transfers |

The housekeeping timer in the repo also sends the claim reminders. Exchange rates need a scheduler set up on the
server.
