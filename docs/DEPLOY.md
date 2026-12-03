# Deploying InvoiceIQ (one container: API + UI + OCR)

The `Dockerfile` builds the React UI and a Python 3.10 image with Tesseract OCR. Uvicorn serves both the API and the UI on `$PORT`. At startup, `scripts/docker-entrypoint.sh` creates or migrates the database and imports the seed; this is idempotent.

The image never contains the test answer keys (`data/tests`, `demo_inputs/expected_unseen.json` are in `.dockerignore`).

## Option 0: Hugging Face Spaces (free, no credit card)

1. Create a free account at huggingface.co. Under **Settings → Access Tokens**, create a **Write** token.
2. In PowerShell, from the project folder:
   ```powershell
   pip install huggingface_hub
   $env:HF_TOKEN="hf_..."; $env:GEMINI_API_KEY="..."; $env:INVOICEIQ_ACCESS_PASSWORD="..."
   python scripts/deploy_hf.py
   ```
   The script creates a Docker Space, stores the key and password as Space **secrets**, and uploads the git-tracked files. The test answer keys are left out.
3. Watch the build in the Space's **Logs** tab. It takes about 5–8 minutes.
4. Open `https://<user>-invoiceiq.hf.space` and log in as `demo` with your password. Use this direct URL rather than the huggingface.co page, which shows the app in a frame.

**Free plan details:**
- **Hardware:** 2 vCPU and 16 GB RAM.
- **Sleep:** the Space sleeps after 48 h without visits and wakes on the next visit.
- **Data:** data resets on restart.
- **Visibility:** a public Space shows its source files; the app itself is behind the password.

## Option A: Render (Blueprint; needs a card even for the free plan)

1. **Put the project in a GitHub repository.** Private is fine.
   ```powershell
   git init; git add .; git commit -m "InvoiceIQ"
   git branch -M main; git remote add origin https://github.com/<you>/invoiceiq.git; git push -u origin main
   ```
   `.gitignore` already excludes `storage/`, `node_modules/`, `frontend/dist/` and `.env`.
2. **Create the service.** On render.com, choose **New → Blueprint**, then pick the repository. Render reads `render.yaml`.
3. **Set the secrets** in the dashboard. They are never committed.
   - `GEMINI_API_KEY`: from Google AI Studio ("Get API key"). Or set `OPENAI_API_KEY` instead. The model defaults to `gemini-3.5-flash-lite`. If the key can't use it, run `python scripts/check_llm.py` locally and set `INVOICEIQ_GEMINI_MODEL`.
   - `INVOICEIQ_ACCESS_PASSWORD`: protects the public URL. The login user is `demo`; share the password with your interviewer.
4. **Deploy.** The first build takes about 5–8 minutes. Then open `https://<service>.onrender.com` and check **System Status**.

**Free plan caveats:**
- **Sleep:** the service sleeps after about 15 minutes idle; the first request takes about a minute to wake it. Open it before the demo.
- **Data reset:** data resets on every restart or redeploy, which is a clean demo state.
- **Persistence:** for persistent data, use the *Starter* plan plus a disk mounted at `/app/storage`.

## Option B: Railway / Fly.io / any Docker host

```bash
docker build -t invoiceiq .
docker run -p 8000:8000 -e GEMINI_API_KEY=... -e INVOICEIQ_ACCESS_PASSWORD=... -v invoiceiq-data:/app/storage invoiceiq
```

Railway: choose **New project → Deploy from GitHub repo**; it detects the Dockerfile. Add the same variables and a volume at `/app/storage`.

## Optional: real e-mail intake (IMAP)

Point the app at a mailbox and invoices emailed to it are processed automatically. For Gmail:
1. Enable 2-step verification.
2. Create an **App password**.
3. Set:
   - `INVOICEIQ_IMAP_HOST=imap.gmail.com`
   - `INVOICEIQ_IMAP_USER=<address>`
   - `INVOICEIQ_IMAP_PASSWORD=<app password>`
   - optionally `INVOICEIQ_IMAP_POLL_SECONDS=30`

Unread messages are processed and marked read. Use a dedicated test mailbox.

## Security notes

- **Access:** single shared demo password (HTTP Basic over the host's HTTPS). It is not user accounts or roles.
- **Production mode:** in production, CORS is off (same origin) and the demo reset is refused.
- **Secrets:** API keys and mailbox passwords live only in host environment variables, never in the image, the UI or the logs.
