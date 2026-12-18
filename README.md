# Razorpay Payment Recovery Brain

An AI-assisted payment recovery backend built with FastAPI and PostgreSQL.

## Features

- Payment event ingestion
- Idempotent event processing
- Payment and order state management
- Refund processing
- JWT authentication
- Audit logging
- PostgreSQL database
- Automated integration tests

## Tech Stack

- Python 3.12
- FastAPI
- PostgreSQL 16
- SQLAlchemy
- Alembic
- PyJWT
- Razorpay SDK
- Anthropic SDK
- Pytest

## Setup

### 1. Configure environment

Copy the example environment file:

```bash
cp .env.example .env