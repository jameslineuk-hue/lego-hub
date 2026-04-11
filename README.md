---
title: Lego Master Hub
emoji: 🧱
colorFrom: yellow
colorTo: red
sdk: docker
app_port: 7680
pinned: false
---

# Lego Master Hub

A management system for Lego parts and sets, integrating with Rebrickable and Brickset.

## Deployment on Hugging Face Spaces

This application is configured to run on Hugging Face Spaces using Docker.

### Environment Variables

To run correctly, the following **Secrets** should be set in your Space settings:

- `DATABASE_URL`: Your PostgreSQL connection string.
- `BRICKSET_API_KEY`: Your Brickset API key.
- `BRICKSET_USERNAME`: Your Brickset username.
- `BRICKSET_PASSWORD`: Your Brickset password.

### Local Development

To run locally:
1. Create a virtual environment: `python -m venv .venv`
2. Activate it: `source .venv/bin/activate` (Mac/Linux) or `.venv\Scripts\activate` (Windows)
3. Install dependencies: `pip install -r requirements.txt`
4. Run the app: `python app.py` (App will be available at http://127.0.0.1:7680 by default) or use `start.sh`.
