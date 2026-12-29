# One Roof API

The backend of One Roof, a household coordination app for flatmates: chores that take turns, favors, a shared calendar, and an assistant that understands Hinglish. The website is in [one-roof](https://github.com/sarthakastic/one-roof).

- FastAPI modular monolith: each feature in `app/modules/` has its own models, schemas, service and router
- Postgres with SQLAlchemy (async) and Alembic
- Supabase Auth with **Google login**.

## How login works

**Google**

```
Browser ──signInWithOAuth──▶ Supabase ──▶ Google ──▶ Supabase ──code──▶ /auth/callback ──▶ session (JWT)
Browser ──Bearer JWT──▶ FastAPI (verifies via JWKS, creates the user on the first call)
```

**WhatsApp** (hidden unless `NEXT_PUBLIC_WHATSAPP_LOGIN=true`)

```
Browser ──signInWithOtp(phone)──▶ Supabase Auth ──Send SMS hook──▶ FastAPI /hooks/supabase/send-sms
                                                                    └─▶ WhatsApp Cloud API (auth template)
Browser ──verifyOtp(code)──▶ Supabase Auth ──▶ session (JWT)
Browser ──Bearer JWT──▶ FastAPI (verifies via JWKS, provisions user on first call)
```

Someone can connect both in My account and keeps one account, because `users.id` is the Supabase user id.

FastAPI is the only thing that reads or writes the database. The browser talks to Supabase only for auth.

## How quick add works

```
"Rahul cleans the kitchen every Sunday"
   │  POST /workspaces/{id}/quick-add
   ▼
FastAPI ──sentence + today's date──▶ Gemini (answers in a fixed JSON shape)
   │  checks dates, matches names to flatmates
   ▼
The normal form opens, filled in ──person checks and saves──▶ the normal endpoint
```

- **The AI never writes to the database.** It only fills in a form that the person submits.
- **Little leaves the server:** the sentence and the date. Names are matched in FastAPI, and `ai_calls` stores time, tokens and status, never the sentence.
- **Limits:** `AI_DAILY_LIMIT` per person over 24 hours. Without `GEMINI_API_KEY`, quick add says it isn't set up and everything else works.
- **One provider file:** `app/modules/ai/provider.py` is the only code that knows about Gemini.
- On Gemini's free plan Google may use what people type, and it can't be offered to people in the EEA, Switzerland or the UK. Move to a paid plan or another provider before real users.

**Accuracy** on 70 made-up English, Hindi and Hinglish sentences (28 Dec 2026, one run, `gemini-3.5-flash-lite`): 69 fully right, typical wait 1.4 s. An earlier run on the same sentences got 63; the misses led to fixes, so expect somewhat less on new sentences. Run it again after changing the prompt or model:

```bash
venv/bin/python -m scripts.eval_quick_add            # about 5 minutes on the free plan
```

## How the assistant works

```
"Who's home this weekend?"
   │  POST /workspaces/{id}/assistant  (the chat so far)
   ▼
FastAPI ──question + list of lookups──▶ Gemini
   ◀──"run look_up_days for 2–3 Jan"──
   │  runs it as the person asking, through the same services as the screens
   ──results──▶ Gemini ──▶ short answer + links to the screens it came from
```

- **Lookups are read only.** The five in `app/modules/ai/assistant.py` can't change anything, and each one checks that the person lives in the flat.
- **What Gemini gets:** the question, names, and titles, dates and states of chores, favors, events and trips. Never notes, status messages, phone numbers, emails or addresses.
- **FastAPI does the counting** ("who did the most chores"), because models miscount.
- **Limits:** at most 4 rounds and 30 seconds per question, and `AI_ASSISTANT_DAILY_LIMIT` per person. Chats aren't stored.
- **Accuracy of answers:** before commands were added, the facts were right in all 20 test questions about a made-up flat (28 Dec 2026, `gemini-3.5-flash-lite`, typical wait 1.8 s). How to run it is at the top of `scripts/eval_assistant.py`.

### Commands

```
"bartan ho gaye aur Rahul ko bolo doodh le aaye"
   │  Gemini asks for move_chore and add_item
   ▼
FastAPI finds the real card and checks the move makes sense ──▶ two cards, nothing saved
   │  Approve
   ▼
The normal endpoint, the same as doing it by hand (rules, history, notifications)
```

- **It can:** move a chore card, hand a turn over, answer or close a favor, and add a chore, favor, event or days away (`app/modules/ai/actions.py`). It can't edit or remove chores and events, or touch people and settings.
- **Approving a chore card reads the board first.** If a flatmate changed that turn in the meantime, the card says so instead of overwriting it.
- **Accuracy:** 23 of 24 mostly Hinglish commands led to the right cards on the first run, and the 10 rerun after fixes were all right (28 Dec 2026, typical wait 3.6 s). See `scripts/eval_commands.py`.

### Voice

The mic records up to 30 seconds in the browser and posts it to `/workspaces/{id}/transcribe`. Gemini writes it down, and the text then goes the same way as typed text. One Roof doesn't keep recordings, but Google receives them. Browsers only allow the mic on `localhost` and `https`. `AI_VOICE_DAILY_LIMIT` caps it per person.

## Accounts and privacy

- **Deleting an account** (`DELETE /me`) leaves every flat, erases the email, phone and profile name, and removes the Supabase login. If removing the login fails, nothing changes. The flats' history stays, including names in it, because it belongs to everyone who lived there. It needs `SUPABASE_SECRET_KEY`; without it, the API refuses instead of half deleting.
- An only admin has to hand over first.
- When the Gemini plan or provider changes, update the website's privacy page.

## Local development

Needs Python 3.13 and Postgres 18.

```bash
python3.13 -m venv venv && venv/bin/pip install -r requirements-dev.txt
cp .env.example .env        # fill in values (see "External setup")
venv/bin/alembic upgrade head
venv/bin/uvicorn app.main:app --reload --port 8000
```

Tests need a local Postgres database named `flatops_test` (override with `TEST_DATABASE_URL`):

```bash
createdb flatops_test
venv/bin/python -m pytest
```

### Tunnel (so Supabase and Meta can reach your local API)

```bash
ngrok http 8000
```

Use the printed `https://` address for the Supabase hook and the Meta webhook.

## Deploying

Runs on Vercel, which finds `app/main.py` by itself. `vercel.json` picks Mumbai, next to the database, and `.python-version` picks Python 3.13.

1. Supabase → **Connect** shows two pooler addresses. Both need `postgresql+asyncpg://` at the start and `?ssl=require` at the end.
   - **Transaction pooler** (port 6543): the `DATABASE_URL` on Vercel. `app/core/db.py` sees the port and stops reusing connections and prepared statements.
   - **Session pooler** (port 5432): for migrations, run from your own machine:

     ```bash
     DATABASE_URL='<session pooler address>' venv/bin/alembic upgrade head
     ```

2. Set these on Vercel, for **Production** only: `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `SEND_SMS_HOOK_SECRET`, `GEMINI_API_KEY` and `TELEGRAM_BOT_TOKEN` (optional), `CORS_ORIGINS` (the website's address), and `CLIENT_IP_HEADER=x-forwarded-for`, which Vercel sets itself.
3. Open `/health`. It answers `{"status":"ok"}` when the database is reachable.

Migrations never run by themselves. Run them before pushing code that needs them.

## External setup

### Google login
1. Google Cloud → Google Auth Platform → **Clients** → Create, type **Web application**.
   - Authorized JavaScript origin: `http://localhost:3000`
   - Authorized redirect URI: `https://<project-ref>.supabase.co/auth/v1/callback`
2. Supabase → Authentication → Sign In / Providers → **Google**: turn on, paste the client ID and secret.
3. Supabase → Authentication → URL Configuration: add `http://localhost:3000/auth/callback` to the redirect URLs.
4. Supabase → Authentication → Sign In / Providers: turn on **Allow manual linking** (used by Connect Google).
5. Google Auth Platform → **Audience**: publish the app before other people use it.

When you deploy, add the real domain to the origin in step 1 and its `/auth/callback` in step 3.

### Telegram updates
1. In Telegram, message **@BotFather**, send `/newbot` and put the token in `TELEGRAM_BOT_TOKEN`. Keep it secret: whoever has it controls the bot.
2. Tell Telegram where the API is, once per address or new token:

   ```bash
   venv/bin/python -m scripts.telegram set-webhook https://<api>   # again when the bot learns new things
   venv/bin/python -m scripts.telegram check
   ```

On your own machine, make a second bot and run `venv/bin/python -m scripts.telegram poll` instead. Buttons in messages open the first address in `CORS_ORIGINS`, if it's https.

### Meta (WhatsApp Cloud API)
1. Create an app at developers.facebook.com with the **Connect with customers through WhatsApp** use case, and a business portfolio.
2. On **API Setup**, add your own number under **To** and send the sample message.
3. In Business Settings, add a **System user**, assign it the app and the WhatsApp account, and generate a token with `business_management`, `whatsapp_business_messaging` and `whatsapp_business_management`.
4. Fill in `.env`: `WA_PHONE_NUMBER_ID`, `WA_BUSINESS_ACCOUNT_ID` (both on API Setup), `WA_ACCESS_TOKEN` and `WA_APP_SECRET` (App settings → Basic).
5. Create the login template and send yourself a test code:

   ```bash
   venv/bin/python -m scripts.whatsapp create-template
   venv/bin/python -m scripts.whatsapp check              # repeat until it says approved
   venv/bin/python -m scripts.whatsapp send-test 98XXXXXXXX
   ```

6. Optional, for delivery status: webhook callback `https://<api>/webhooks/whatsapp`, verify token = `WA_VERIFY_TOKEN`, subscribe to `messages`.
7. To go live: your own number (one not in use on WhatsApp), a display name, a payment method and a privacy policy URL.

### Supabase
1. New project in `ap-south-1` (Mumbai).
2. Auth → Sign In / Providers: **Google on**, **Phone on**, **Email off**, everything else off.
3. Auth → Hooks: **Send SMS hook**, HTTPS, `https://<api>/hooks/supabase/send-sms`. Copy the secret into `SEND_SMS_HOOK_SECRET`.
4. OTP length 6, expiry 300 s. Set SMS rate limits.
5. Auth → Bot protection: Cloudflare Turnstile (secret key). Put the site key in `NEXT_PUBLIC_TURNSTILE_SITE_KEY`.
6. Optionally add test phone numbers with fixed OTPs for development.
7. URL configuration: site URL + `http://localhost:3000`.
8. **Disable the Data API** (or remove `public` from exposed schemas). Tables also have RLS enabled with no policies.
9. Copy the project URL + publishable key (client) and the connection string, then run `alembic upgrade head` (see "Deploying").

## Notes
- **Try the demo** uses Supabase's anonymous sign-ins (Auth -> Sign In / Providers). Each guest gets their own sample flat (`app/modules/demo/`), marked by `users.is_demo`. Routes that reach outside it take `RealUser` instead of `CurrentUser`. Limits are the `DEMO_*` settings.
- The bot also takes text and voice notes (`app/modules/telegram/chats.py`). It uses the same assistant, daily limits and approval step as the app, and every change goes through the same services. It remembers the last few messages for 15 minutes.
- Telegram gets the same news as the bell, after it's saved and just before the response (`app/modules/telegram/outbox.py`). If Telegram is down, the update is only in the app. New notifications need a sentence in `telegram/wording.py` too.
- New Meta businesses can message 250 people per 24 h. Some developers report that Meta refuses login templates (error 2388185) until the business is verified; Meta's docs don't say.
- OTPs are never stored or logged. `whatsapp_message_logs` records only message ids and delivery status.
- Requests are limited per address (`REQUESTS_PER_MINUTE`), counted in memory. On Vercel each running copy counts for itself, so the real limit is looser; add a firewall rate limit there too.
- `/docs` only works with `SHOW_API_DOCS=true`.
