# 🏞️ Coochbehar Travels Backend API

> **Tour Marketing + Visitor Analytics + Enquiry & Lead-Generation System**

A modern, scalable backend architecture built with **FastAPI**, **SQLAlchemy 2.0**, **Alembic**, and **UV**. This system empowers tour operators and travel agencies to manage tour packages, capture and analyze web visitor traffic, process custom enquiries, and score sales leads seamlessly.

---

## 🌟 Key Features

### 1. 🎯 Tour Marketing Engine
* **Tour Packages & Pricing**: Manage multi-day tour itineraries, highlights, route stops, and media galleries.
* **Departures & Scheduling**: Real-time management of active tour departures, seat limits, and availability.
* **Accommodations & Transport**: Integrated hotel room management and vehicle fleet listings.
* **Reviews & Ratings**: Verified customer reviews and rating calculations for packages.

### 2. 📊 Visitor Analytics Tracking
* **Visitor Identity**: Track anonymous visitors across web sessions using unique UUID identifiers.
* **Session Telemetry**: Track session durations, entry/exit pages, referrer sources, device types, and locations.
* **Granular Event Logs**: Record user interaction events (clicks, package views, enquiry button triggers, form drop-offs).

### 3. 💼 Enquiry & Lead-Generation System
* **Automated Lead Scoring**: Calculate lead scores dynamically based on visitor behavior and engagement depth.
* **Custom Tour Enquiries**: Process tailored travel requests including budgets, group sizes, and custom requirements.
* **Direct Bookings**: Manage hotel room bookings and vehicle rental reservations.
* **Sales Pipeline Management**: Lead status tracking (`new`, `contacted`, `qualified`, `converted`, `lost`) and sales team assignment.

### 4. 👥 Real-Time Visitor Monitoring
* **Live admin presence**: Admin and staff users subscribe to a dedicated realtime room for active visitors.
* **Anonymous and authenticated tracking**: Each visitor gets a persistent `visitor_id` and a live session context; authenticated customers are linked to the same identity when available.
* **Session lifecycle events**: The socket layer emits `visitor_connected`, `visitor_disconnected`, `page_view`, `page_navigation`, `activity`, `click`, `session_updated`, `visitor_identified`, and `visitor_location_updated` without requiring a page refresh.
* **Presence and analytics separation**: The socket layer maintains transient active-visitor state, while the existing database models continue to persist historical analytics and sessions.

#### Socket event reference
| Event name | Direction | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `visitor_connected` | Backend → Admin | Admin/Staff socket room | A visitor enters the live feed. |
| `visitor_disconnected` | Backend → Admin | Admin/Staff socket room | A visitor closes or loses the connection. |
| `page_view` | Enduser → Backend → Admin | Anonymous or authenticated visitor | Tracks route and page transitions. |
| `page_navigation` | Enduser → Backend → Admin | Anonymous or authenticated visitor | Tracks previous/current page navigation changes. |
| `activity` | Enduser → Backend → Admin | Anonymous or authenticated visitor | Records contextual activity like search, filter, or form focus. |
| `click` | Enduser → Backend → Admin | Anonymous or authenticated visitor | Captures meaningful click events only. |
| `session_updated` | Backend → Admin | Admin/Staff socket room | Pushes latest active visitor location and session state. |
| `visitor_identified` | Enduser → Backend → Admin | Anonymous or authenticated visitor | Links visitor metadata to an authenticated customer when available. |
| `visitor_location_updated` | Enduser → Backend → Admin | Anonymous or authenticated visitor | Updates location, source, and referrer metadata. |

> The official realtime contract lives in the dedicated module under `app/realtime`. The legacy `app/services/socket_service.py` remains for other business notifications, while visitor presence is centralized in the dedicated realtime layer.

---

## 🛠️ Technology Stack

| Component | Tech |
| :--- | :--- |
| **Language** | Python 3.14+ |
| **Framework** | [FastAPI](https://fastapi.tiangolo.com/) |
| **Package Manager** | [UV](https://github.com/astral-sh/uv) |
| **ORM** | [SQLAlchemy 2.0](https://www.sqlalchemy.org/) |
| **Migrations** | [Alembic](https://alembic.sqlalchemy.org/) |
| **Database** | PostgreSQL (`psycopg3`) / MySQL (`pymysql`) |
| **API Reference** | [Scalar API Reference](https://github.com/scalar/scalar) (`scalar-fastapi`) |

---

## 📂 Exact Project Structure

```text
Coochbehar-Travels/
├── .env                                  # Environment variables configuration
├── .gitignore                            # Git ignore paths
├── .python-version                       # Python runtime specification
├── README.md                             # Project documentation
├── alembic.ini                           # Alembic configuration
├── pyproject.toml                        # Project dependencies & build settings
├── schema.sql                            # Database schema SQL dump
├── uv.lock                               # Locked dependency resolution tree
│
├── alembic/                              # Alembic Database Migrations
│   ├── README
│   ├── env.py                            # Migration environment script
│   ├── script.py.mako                    # Migration file generation template
│   └── versions/                         # Migration scripts folder
│       ├── 0dbda10269c2_create_travel_models.py
│       ├── 1ea1e27a822b_update_travel_database.py
│       ├── 331314bca490_update_travel_database.py
│       ├── 460cc29ba7ef_update_travel_database.py
│       ├── 4a63850aeba4_update_travel_database.py
│       ├── 6afe40f9288f_update_travel_database.py
│       ├── a0d5c38c7192_create_travel_models.py
│       ├── b12268fad676_initial_migration.py
│       └── fd467279d917_update_travel_database.py
│
└── app/                                  # Main Application Source
    ├── __init__.py
    ├── main.py                           # FastAPI application entry point & routes
    │
    ├── api/                              # API Layer
    │   ├── serializer/                   # Data serialization schemas
    │   ├── v1/                           # API Version 1
    │   │   └── endpoints/                # Route handlers / controllers
    │   └── v2                            # Future API Version 2 stub
    │
    ├── core/                             # Core Application Configuration
    │   └── config.py                     # Environment settings loader
    │
    ├── db/                               # Database Configuration
    │   └── database.py                   # Engine initialization & session dependency
    │
    ├── middleware/                       # Custom HTTP Middlewares
    │
    ├── models/                           # SQLAlchemy Data Models
    │   ├── __init__.py                   # Central export for all ORM models
    │   ├── base.py                       # Declarative Base class
    │   ├── lead.py                       # Lead management model
    │   ├── review.py                     # Package reviews model
    │   ├── room.py                       # Hotel room inventory model
    │   ├── tour_departure.py             # Scheduled tour departure model
    │   ├── tour_gallery.py               # Tour photo/video media model
    │   ├── tour_highlight.py             # Tour package features model
    │   ├── tour_itinerary.py             # Daily itinerary schedule model
    │   ├── tour_package.py               # Tour package catalog model
    │   ├── tour_route_stop.py            # Key transit stops & locations model
    │   ├── user.py                       # System user & admin model
    │   ├── vehicle.py                    # Transport vehicle fleet model
    │   ├── visitor.py                    # Web visitor identifier model
    │   ├── visitor_event.py              # Granular visitor event tracking model
    │   └── visitor_session.py            # Visitor navigation session model
    │
    ├── repository/                       # Data Access Layer (Repositories)
    ├── schemas/                          # Pydantic Schemas (Request/Response)
    ├── services/                         # Business Logic Layer
    └── utils/                            # Shared Utilities & Helpers
```

---

## 🚀 Setup & System Startup Guide

### 1. Prerequisites
Ensure you have **Python 3.14+** and **[uv](https://astral.sh/uv)** installed.

### 2. Environment Configuration
Create a `.env` file in the root directory (or update existing `.env`):

```env
DATABASE_URL=postgresql+psycopg://USERNAME:PASSWORD@HOST:PORT/DATABASE
CORS_ORIGINS=https://your-frontend.onrender.com
GOOGLE_CLIENT_ID_ADMIN=your-admin-web-client-id
GOOGLE_CLIENT_ID_ENDUSER=your-enduser-web-client-id
GOOGLE_CLIENT_ID_ANDROID_DEBUG=your-android-debug-client-id
GOOGLE_CLIENT_ID_ANDROID_RELEASE=your-android-release-client-id
CDN_BASE_URL=https://cdn.gantabyaa.com
CDN_STORAGE_PATH=/home/gantabyaa-cdn/htdocs/cdn.gantabyaa.com
GEOLITE2_CITY_DB_PATH=/opt/geoip/GeoLite2-City.mmdb
CDN_MAX_IMAGE_SIZE_MB=10
CDN_MAX_VIDEO_SIZE_MB=100
CDN_MAX_PDF_SIZE_MB=20
CDN_MAX_VIDEO_DURATION_SECONDS=600
CDN_MAX_IMAGE_DIMENSION=4096
CDN_IMAGE_COMPRESSION_ENABLED=true
CDN_VIDEO_COMPRESSION_ENABLED=true
CDN_ANTIVIRUS_ENABLED=true
CDN_ANTIVIRUS_SOCKET=/run/clamav/clamd.ctl
CDN_UPLOAD_RATE_LIMIT=10
CDN_UPLOAD_RATE_WINDOW_SECONDS=3600
```

### Play Store demo customer sign-in

For Play Store review, the customer OTP flow can use a fixed code for one
dedicated test identifier. Enable it only when needed:

```env
PLAYSTORE_DEMO_LOGIN_ENABLED=true
PLAYSTORE_DEMO_IDENTIFIER=+919900001234
PLAYSTORE_DEMO_OTP=123456
```

Replace the example identifier with a dedicated test account identifier. The
mode is disabled by default and applies only to `LOGIN` OTP requests for that
exact normalized identifier. It skips SMS delivery but still creates the
standard expiring, attempt-limited OTP challenge and uses the regular customer
login/session flow. The first successful login creates the customer account.
The fixed OTP is not included in production API responses. Do not configure a
real customer's identifier for this feature.

Visitor location fallback uses a local MaxMind GeoLite2 City database. Install the
`geoip2` Python dependency and place the licensed `GeoLite2-City.mmdb` file at
`GEOLITE2_CITY_DB_PATH`; if the file is unavailable, visitor identification
continues without IP-derived location.

Set `CORS_ORIGINS` in Render to the exact browser origin(s) that call this API,
separated by commas. Include the scheme and port when needed, but do not add a
trailing slash. For example:

```env
CORS_ORIGINS=https://coochbehartravels.com,https://admin.coochbehartravels.com
```

Google sign-in uses ID tokens and requires only OAuth client IDs; do not add a
Google client secret to this backend. The admin client ID is accepted only by
the admin login flow, while the end-user web and Android IDs are accepted only
by the customer login flow. Android debug IDs are accepted only when
`IS_DEVELOPMENT=true`.

The file endpoint is `POST /api/v1/public/files/upload`. It requires the standard
Bearer JWT and is available to authenticated admin, staff, and customer actors.

The endpoint validates the actual file content, scans it when
`CDN_ANTIVIRUS_ENABLED=true`, and stores supported media under the server-only
`temporary-uploads/` directory. Its `url` field is a bearer-authenticated API
download path, not a public CDN URL. Business logic can later promote the
server-generated temporary path into an allowlisted public folder or private
document directory. Upload limits are stored in the shared application database
and apply per authenticated actor and direct peer IP across API workers. Apply
the Alembic migration before deploying this version.

Existing documents stored in the root-level `customer-documents/` and
`admin-documents/` directories must be migrated before serving the new version.
Back up the CDN directory and database, then manually move the files into the
matching `private/` subdirectories and update each existing document's
`file_url` to its private relative path while old application workers are
drained. Verify every stored path against its document and confirm that the
legacy directories are empty before serving the new version. Keep the origin
deny rules for `/private/`, `/temporary-uploads/`, and `/.upload-staging/` in
place throughout the transition.

Video uploads require `ffprobe`; compression also requires `ffmpeg`. When
antivirus is enabled, the API uses `CDN_ANTIVIRUS_SOCKET` when configured and
fails uploads closed if the scanner is unavailable. The VPS configuration uses
`/run/clamav/clamd.ctl`, which must be accessible to the API service user. TCP
host/port settings remain available only when no Unix socket is configured.
The health response exposes only scanner state (`disabled`, `unchecked`,
`available`, or `unavailable`).

*Example for local PostgreSQL:*
```env
DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/coochbehar_travels
```

---

### 3. Database Setup & Alembic Migrations

Execute database migrations using `uv` to ensure your database schema is up to date:

1. **Generate New Migration Revision** (when SQLAlchemy models are updated):
   ```bash
   uv run python -m alembic revision --autogenerate -m "create travel models"
   ```

2. **Apply Migrations to Database**:
   ```bash
   uv run python -m alembic upgrade head
   ```

#### Additional Helper Commands:
* **Check Migration Status**:
  ```bash
  uv run python -m alembic current
  ```
* **Verify Schema & Model Sync**:
  ```bash
  uv run python -m alembic check
  ```
* **Rollback Last Migration**:
  ```bash
  uv run python -m alembic downgrade -1
  ```
* **Admin Seed Script**
  ```bash
  uv run python scripts/seed_admin.py
  ```
---

### 4. Running the Development Server

Start the FastAPI application server with hot-reloading enabled:

```bash
uv run uvicorn app.main:app --reload
```
*(Or via python module launcher if using Windows UV wrapper)*:
```bash
uv run python -m uvicorn app.main:app --reload
```

The application will start running at: `http://127.0.0.1:8000`

---

## 📑 Interactive Documentation with Scalar

This project exclusively uses **Scalar API Reference** (via `scalar-fastapi`) as its primary documentation UI framework (replacing standard Swagger UI).

Once the server is running, access the interactive Scalar API documentation at:

* 🌈 **Scalar Documentation**: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) (or [http://127.0.0.1:8000/scalar](http://127.0.0.1:8000/scalar))

### Customer Transactions API

Customer transaction endpoints are grouped under `/api/v1/transactions`. Both require a customer Bearer token; the customer is taken from the authenticated token, so these endpoints do not accept a customer ID.

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/v1/transactions/balance` | Get the authenticated customer's wallet balance and currency. |
| `GET` | `/api/v1/transactions` | List the authenticated customer's financial transactions, newest first. |

The balance is computed from completed ledger entries as total wallet credits minus total wallet debits. Pending, failed, cancelled, and reversed transactions do not contribute to the balance.

The transaction list supports `page` (default `1`, minimum `1`) and `page_size` (default `20`, range `1` to `100`). It returns the financial transaction fields, including amount, type, category, status, payment method, reference, related booking ID, and transaction date, in the standard paginated response envelope.

### Enquiry API

End-user enquiry routes are grouped under `/api/v1/enquiries`:

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `POST` | `/api/v1/enquiries` | Submit an enquiry and create its sales lead. |
| `POST` | `/api/v1/enquiries/custom` | Submit a custom tour request and create its sales lead. |
| `PATCH` | `/api/v1/enquiries/{enquiry_id}` | Update the customer's own enquiry details, including hotel category, room type, vehicle type, traveller counts, dates, budget, and contact fields. Enquiry status is not editable here. |
| `GET` | `/api/v1/admin/enquiries` | List enquiries with optional status and type filters. |
| `GET` | `/api/v1/admin/quotations/enquiries` | List enquiries with no quotation or whose latest quotation is `REJECTED`, `EXPIRED`, or `CANCELLED`, regardless of enquiry status. |
| `GET` | `/api/v1/admin/enquiries/{enquiry_id}` | Retrieve an enquiry, including custom tour and requester contact fields. |
| `PATCH` | `/api/v1/admin/enquiries/{enquiry_id}` | Update enquiry status, subject, or message. |

Fixed and custom requests accept `name` and `mobile` contact fields. They are persisted as `enquirer_name` and `enquirer_phone`, which preserves anonymous visitor contact details, and the linked `leads` row is created automatically. Custom requests are stored with `enquiry_type=CUSTOM_TOUR`.

The customer PATCH route requires authentication and only updates enquiries owned by the authenticated customer. It accepts a partial JSON body; omitted fields remain unchanged. Contact names and phone numbers also accept the legacy aliases `enquirer_name`, `enquirer_phone`, and `mobile`.

The quotation-enquiry endpoint is restricted to admin/staff users. An enquiry is eligible if it has no quotation, or its latest quotation was rejected, expired, or cancelled. A draft, sent, viewed, or accepted latest quotation blocks another quotation. Enquiry status does not affect eligibility. The endpoint returns the standard paginated response and accepts `page` (default `1`) and `page_size` (default and maximum `100`).

### Quotation API

Quotation routes are split by audience:

| Audience | Base path | Authentication |
| :--- | :--- | :--- |
| Admin/staff | `/api/v1/admin/quotations` | Bearer JWT for an active `ADMIN` or `STAFF` account |
| Customer | `/api/v1/quotations` | Bearer JWT for the quotation owner |

#### Admin/staff quotation endpoints

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/v1/admin/quotations` | List quotations with optional `status`, `search`, `enquiry_id`, `page`, and `page_size` filters. |
| `GET` | `/api/v1/admin/quotations/enquiries` | List enquiries eligible for a new or revised quotation. |
| `POST` | `/api/v1/admin/quotations` | Create a draft quotation and return the created quotation in `data`. |
| `GET` | `/api/v1/admin/quotations/{quotation_id}` | Retrieve the full quotation. |
| `POST` | `/api/v1/admin/quotations/{quotation_id}/versions` | Create the next version and return it in `data`. |
| `PATCH` | `/api/v1/admin/quotations/{quotation_id}` | Partially update a draft or rejected quotation and return the updated quotation in `data`. |
| `PATCH` | `/api/v1/admin/quotations/{quotation_id}/status` | Change the quotation status and, for selected statuses, its status timestamp. |
| `GET` | `/api/v1/admin/quotations/{quotation_id}/pdf` | Download the quotation PDF as a protected file attachment; hotel and vehicle details are excluded. |
| `POST` | `/api/v1/admin/quotations/{quotation_id}/send` | Email the quotation PDF and mark it as sent. |
| `POST` | `/api/v1/admin/quotations/{quotation_id}/convert` | Convert a customer-linked quotation into an offline confirmed booking. The optional legacy `booking_type` label is ignored; the booking type is derived from the package or destination. |
| `DELETE` | `/api/v1/admin/quotations/{quotation_id}` | Permanently delete a quotation. |

Valid quotation statuses are `DRAFT`, `SENT`, `VIEWED`, `ACCEPTED`, `REJECTED`, `EXPIRED`, and `CANCELLED`. A new quotation is allowed only after the latest quotation is `REJECTED`, `EXPIRED`, or `CANCELLED`; otherwise the API returns `409 Conflict`.

Quotation cost items use `item_type` values `hotel`, `transport`, `flight`, `train`, `activity`, `guide`, `permit`, `transfer`, or `other`. Hotel records may be supplied only alongside hotel items, and vehicle records only alongside `transport` or `transfer` items.
New quotations may be saved as drafts with incomplete information. `tour_name`, `hotels`, `vehicles`, `items`, and `itinerary` are optional on creation; `save_as_draft` defaults to `true`. Hotel and vehicle details can be added through quotation updates after the matching cost items are available.

The create payload requires `enquiry_id` and `tour_name`. Item totals are calculated as `unit_price * quantity` by the server. Package totals are `subtotal - discount_amount + tax_amount`, with a minimum total of zero. `subtotal`, `discount_amount`, `tax_amount`, and `total_amount` may be omitted where their defaults or recalculation rules apply.

#### Customer quotation endpoints

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/v1/quotations/enquiry/{enquiry_code}` | List quotation versions for the customer's own enquiry; linked package, variant, and destination names are included. |
| `GET` | `/api/v1/quotations/{quotation_code}` | Retrieve a quotation by code, including linked package, variant, and destination names. |
| `POST` | `/api/v1/quotations/{quotation_code}/accept` | Accept a sent/viewed quotation and create a booking using 1-50 traveller records. |
| `POST` | `/api/v1/quotations/{quotation_code}/reject` | Reject a quotation with a reason from 1-2000 characters. |

Acceptance and rejection require the authenticated customer to own the quotation. Accepting is allowed only for `SENT` or `VIEWED` quotations; rejecting is blocked for `ACCEPTED`, `REJECTED`, and `CANCELLED` quotations.

### Promotional Contact Admin API

The admin-only promotional contact management routes are grouped under `/api/v1/admin/promotional-contacts`:

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/v1/admin/promotional-contacts` | List contacts with pagination and optional name, mobile, or email search. |
| `GET` | `/api/v1/admin/promotional-contacts/{contact_id}` | Retrieve a contact. |
| `POST` | `/api/v1/admin/promotional-contacts` | Create a contact. |
| `PATCH` | `/api/v1/admin/promotional-contacts/{contact_id}` | Update a contact. |
| `DELETE` | `/api/v1/admin/promotional-contacts/{contact_id}` | Delete a contact. |
| `GET` | `/api/v1/admin/promotional-contacts/export?format=<format>` | Download contacts in JSON, CSV, or XLSX format. |
| `POST` | `/api/v1/admin/promotional-contacts/import?format=<format>` | Import contacts from a multipart `file` in JSON, CSV, or XLSX format. |

Imports accept a JSON list (or an object with a `contacts` list), or CSV/XLSX files with `name`, `mobile`, and `email` columns. Imports are limited to 25 MB and 10,000 contacts per request.

---

## 🗄️ Database Architecture & Entities

```mermaid
erDiagram
    VISITOR ||--o{ VISITOR_SESSION : "initiates"
    VISITOR_SESSION ||--o{ VISITOR_EVENT : "logs"
    VISITOR ||--o{ ENQUIRY : "submits"
    CUSTOMER ||--o{ ENQUIRY : "submits"
    ENQUIRY ||--o| LEAD : "creates"
    LEAD ||--o{ LEAD_ACTIVITY : "records"
    
    TOUR_PACKAGE ||--o{ TOUR_ITINERARY : "contains"
    TOUR_PACKAGE ||--o{ TOUR_HIGHLIGHT : "features"
    TOUR_PACKAGE ||--o{ TOUR_GALLERY : "includes"
    TOUR_PACKAGE ||--o{ TOUR_DEPARTURE : "schedules"
    TOUR_PACKAGE ||--o{ REVIEW : "receives"
    
    ROOM ||--o{ ROOM_BOOKING : "booked in"
    VEHICLE ||--o{ VEHICLE_BOOKING : "reserved in"
```

## Home page CMS

The home page is stored as validated, versioned JSON in `home_page_versions`.
Run the normal Alembic upgrade before using the editor:

```bash
uv run python -m alembic upgrade head
uv run python scripts/seed_home_page.py
```

The seed command is idempotent and creates the initial published version only
when no published version exists. A draft is created from the current published
version (or the seed) the first time an editor opens the page.

| Method | Path | Access / behavior |
| :--- | :--- | :--- |
| `GET`, `PUT` | `/api/v1/admin/home-page/draft` | `ADMIN` and `STAFF`; writes require the current `rowVersion`. |
| `GET` | `/api/v1/admin/home-page/section-types` | `ADMIN` and `STAFF`; returns the registered schemas, defaults, and field widgets. |
| `GET`, `POST` | `/api/v1/admin/home-page/media` | `ADMIN` and `STAFF`; authenticated, rate-limited uploads use the existing CDN validation and scanner. |
| `POST` | `/api/v1/admin/home-page/preview-token` | `ADMIN` and `STAFF`; creates a read-only token that expires after five minutes. |
| `GET` | `/api/v1/admin/home-page/versions` | `ADMIN` and `STAFF`; lists published and archived history. |
| `POST` | `/api/v1/admin/home-page/publish` | `ADMIN` only; archives the previous publication and records an audit event. |
| `POST` | `/api/v1/admin/home-page/versions/{version_id}/restore` | `ADMIN` only; creates a new draft without changing history. |
| `GET` | `/api/v1/public/home-page` | Returns published content with an ETag and short public cache lifetime. |
| `GET` | `/api/v1/public/home-page?preview={token}` | Returns the signed draft preview with `Cache-Control: no-store`. |

Draft updates use optimistic concurrency; a stale `rowVersion` returns `409`
instead of overwriting another editor's changes. Invalid section fields return
`422` with field paths in `error.details`. Dynamic package and destination
sections keep their existing live data sources and accept only bounded counts
and enumerated filters. Theme and SEO values are part of the versioned config.

### Add a section type in three steps

1. Define a strict Pydantic props model and discriminated section in
   `app/schemas/home_page.py`; register its public schema, default props, and
   widget names in `app/services/home_page_sections.py`.
2. Implement the renderer and register it in
   `GantabyaWeb/src/components/home-page/HomePageSections.jsx`. Keep data
   queries fixed in client code; never accept an admin-provided query or
   Tailwind class.
3. Add a representative section to `app/data/home_page_seed.json` and update
   the bundled `GantabyaWeb/src/homePage/seedConfig.json` to match. Add focused
   schema/renderer tests; the seed parity test must remain green. The admin
   editor builds section fields from `/section-types`, so supported widgets do
   not need per-section admin form code.

For local development, copy each app's `.env.example` to its local environment
file and replace placeholders. The backend needs a strong `JWT_SECRET_KEY`,
database URL, and browser origins in `CORS_ORIGINS`. The client uses
`REACT_APP_API_BASE`; the admin uses `REACT_APP_API_BASE` and
`REACT_APP_CLIENT_BASE` for preview iframe links. Do not commit populated
environment files.
