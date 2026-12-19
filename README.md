# Razorpay Payment Recovery Brain

### AI-Assisted Payment Investigation & Recovery Platform

An AI-assisted payment intelligence platform built to help merchants investigate failed payments, understand failure causes, review recovery recommendations, and track recovery execution.

Built using FastAPI, PostgreSQL, Next.js, and AI-assisted investigation workflows.

> **Simulation Mode:** Recovery execution is currently simulated. No real payments are processed and no customer messages are sent.

## Features

- **Payment investigations** – Review failed payments and identify root causes.
- **AI-assisted explanations** – Generate investigation explanations using an optional Anthropic integration with rule-based fallback.
- **Recovery recommendations** – Suggest alternative recovery actions based on payment failure context.
- **Approval workflow** – Allow merchants to approve or reject recommendations.
- **Execution tracking** – Track recovery action status and verification.
- **Merchant authentication** – JWT-based authentication.
- **Merchant-scoped records** – Separate merchant investigation and recovery data.
- **Audit logging** – Record important application actions.
- **Idempotent processing** – Support safe processing of repeated payment events.
- **Automated testing** – Backend integration and application tests.

## Application Screens

| Screen | Function |
|---|---|
| Overview | Recovery metrics and investigation summary |
| Investigations | Failed-payment diagnosis and recommendations |
| Recovery Actions | Execution history and verification |
| Approvals | Merchant decisions and approval history |

## Technology Stack

**Backend**
- Python 3.12
- FastAPI
- SQLAlchemy
- Alembic
- PostgreSQL 16
- PyJWT
- Razorpay SDK
- Anthropic SDK
- Pytest

**Frontend**
- Next.js 16
- React 19
- TypeScript
- Tailwind CSS

**Infrastructure**
- Docker Compose
- PostgreSQL
- REST APIs

## Architecture

```text
             MERCHANT
                 |
                 v
          Next.js Dashboard
                 |
              REST API
                 |
                 v
           FastAPI Backend
                 |
       +---------+---------+
       |         |         |
       v         v         v
      Auth   Investigation Approval
              Engine     Workflow
                 |
                 v
           Recovery Engine
                 |
                 v
             PostgreSQL
                 |
                 v
          Execution Records
```

## Getting Started

### Prerequisites

- Python 3.12
- Node.js and npm
- Docker Desktop
- Git

### 1. Clone the repository

```bash
git clone https://github.com/Prajbi/razorpay-payment-recovery-brain.git
cd razorpay-payment-recovery-brain
```

### 2. Configure environment variables

```bash
cp .env.example .env
```

Configure the `.env` file:

```env
POSTGRES_USER=recovery
POSTGRES_PASSWORD=change-this-password
POSTGRES_DB=recovery_brain
DATABASE_URL=postgresql+psycopg://recovery:change-this-password@localhost:5432/recovery_brain
JWT_SECRET=replace-with-a-long-random-secret
ANTHROPIC_API_KEY=
```

Use a strong database password and JWT secret. The Anthropic API key is optional.

Never commit `.env` or expose API keys.

### 3. Start PostgreSQL

```bash
docker compose up -d db
```

Check the database container:

```bash
docker compose ps
```

### 4. Configure the backend

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Apply database migrations:

```bash
alembic upgrade head
```

Start the API:

```bash
python -m uvicorn app.main:app --reload
```

Backend:

`http://localhost:8000`

API documentation:

`http://localhost:8000/docs`

### 5. Configure the frontend

Open another terminal:

```bash
cd ~/razorpay-payment-recovery-brain/frontend
npm install
```

Create the frontend environment file:

```bash
echo 'NEXT_PUBLIC_API_URL=http://localhost:8000' > .env.local
```

Start the frontend:

```bash
npm run dev
```

Open:

`http://localhost:3000`

Register a merchant account to access the dashboard.

## Testing

Run backend tests:

```bash
cd backend
.venv/bin/python -m pytest -q
```

**Development verification:** 333 backend tests passed.

Build the frontend:

```bash
cd frontend
npm run build
```

## Security and Reliability

Implemented capabilities include:

- JWT-based authentication
- Merchant-scoped backend data
- Database-backed records
- Idempotent event processing
- Audit logging
- Environment-based secret configuration
- Automated backend tests

Production deployment should additionally include HTTPS, production-grade secret management, restricted database access, monitoring, and deployment-specific security hardening.

## Simulation Status

The current application demonstrates the investigation, recommendation, approval, and recovery-tracking workflow.

- Recovery execution is simulated.
- Simulated success does not mean a payment was recovered.
- Verified recovered revenue is tracked separately.
- No real customer communications are sent.
- A production payment gateway integration is not claimed as complete.

## Future Enhancements

- Production payment gateway integration
- Live payment webhook ingestion
- Advanced AI-based failure analysis
- Automated recovery strategy optimization
- Merchant analytics and reporting
- Production deployment and monitoring

## Repository

[GitHub – Razorpay Payment Recovery Brain](https://github.com/Prajbi/razorpay-payment-recovery-brain)

---

**Built as an AI-assisted payment intelligence and recovery project.**