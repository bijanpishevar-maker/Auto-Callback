# MWC Auto-Callback System

Watches your Movers Who Care dashboard every 60 seconds. When a new lead appears in the **Online Lead Queue** or **Quick Estimates Queue**, it immediately:
1. Sends them an SMS ("we're calling you now")
2. Auto-dials them via Dialpad, connecting the next available rep (round-robin)

After-hours leads (outside Mon–Sat business hours) are queued and called automatically when the next business day starts.

---

## Setup (one-time, ~30 minutes)

### 1. Get your Dialpad API key
1. Log into [dialpad.com](https://dialpad.com)
2. Go to **Settings → Developer → API Keys**
3. Create a new key and copy it

### 2. Get your Dialpad User IDs (for each rep)
1. Go to **Dialpad Admin → Users**
2. Click each rep → the URL will contain their user ID: `dialpad.com/admin/users/123456789`
3. Copy each ID into `.env`

### 3. (Optional) Set up Twilio for SMS
1. Sign up at [twilio.com](https://twilio.com) — ~$1/month for a number
2. Get your Account SID, Auth Token, and phone number
3. Add them to `.env`

### 4. Deploy to Railway

1. Install Railway CLI:
   ```bash
   npm install -g @railway/cli
   ```

2. Create account at [railway.app](https://railway.app) (free tier works)

3. Deploy:
   ```bash
   cd lead_watcher
   railway login
   railway init
   railway up
   ```

4. Add environment variables in the Railway dashboard (copy from `.env.example`)

---

## Update business hours

In `main.py`, find these lines and adjust:

```python
BUSINESS_DAYS  = {0, 1, 2, 3, 4, 5}   # Mon=0, Tue=1, Wed=2, Thu=3, Fri=4, Sat=5
BUSINESS_START = 8                      # 8 AM Mountain Time
BUSINESS_END   = 20                     # 8 PM Mountain Time
```

---

## Add or remove reps

In `.env`, add or remove `REP_N_DIALPAD_ID` entries. The system automatically uses however many are set.

---

## Fine-tuning the scraper

The scraper uses text matching to find the queue tiles. If it's not detecting leads correctly:

1. Log into MWC manually and open DevTools (F12)
2. Inspect the "Online Lead Queue" tile
3. Note the CSS class or element structure
4. Update the `get_queue_counts()` method in `main.py` with a more precise selector

For example, if the tile has `class="tile online-leads"`:
```python
online_el = self._page.locator(".online-leads").first
```

---

## Monitoring

Railway shows live logs. You'll see entries like:
```
2024-01-15 09:03:01  INFO     📊  Queue counts — Online leads: 1  Quick estimates: 0
2024-01-15 09:03:04  INFO     🆕  New lead detected: +18015559999
2024-01-15 09:03:05  INFO     📞  Dialpad call initiated → +18015559999 via rep 123456
2024-01-15 09:03:05  INFO     💬  SMS sent → +18015559999
```
