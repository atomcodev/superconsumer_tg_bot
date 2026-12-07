# Payment approval bot
Python 3.10+ recommended. Install: `python -m pip install -r requirements.txt`.
Copy `.env.example` to `.env`, insert a fresh BotFather token. Run `python get_ids.py` temporarily; have each team member send /start and provide their numeric ID through a trusted channel. Verify their identity independently. Stop the ID helper, fill the four IDs in .env, then run `python bot.py`. Each member should send /start again. Never run both scripts simultaneously. The helper is not the payment bot and exposes only the caller's own ID.

BOSS_ID = @ether_vision; MANAGER_ID = @rosefragrant; USER1_ID = @kangos522128_0x; USER2_ID = @hot_blooded_seiya.

Users use /request; boss /pending; manager /approved; all /history. /cancel cancels input only. History shows latest 20 matching records. The SQLite database retains all records and audit events. Back up the database securely. Run a single bot instance. Keep .env private.

Limitations: no blockchain address or TXID verification, no automatic transfer, no automatic notification retries; use history/queues to recover failed delivery. Manager must independently verify network, address, amount and existing transfers before sending funds. A recorded PAID status is a manual assertion, not on-chain confirmation. Test with dummy requests before use.
