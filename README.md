<!-- Test comment -->
# Mobile Controller - Phase 0/1/2 Starter

Control an AI coding session on your laptop from your phone, over Tailscale.
This is the thin vertical slice: list files, view a file, send a prompt, see
a response. No auth, no diffs, no file writing yet - that's Phase 3+.

## Folder structure

```
mobile-controller/
  desktop/
    server/
      main.py            <- FastAPI server, run this on your laptop
      requirements.txt
  mobile/
    flutter_app/
      pubspec.yaml
      lib/main.dart       <- drop this into a `flutter create` project
  shared/
    protocol/             <- (empty for now, for future shared message schemas)
```

## Step 1: Run the desktop server

1. Open a terminal on your laptop, `cd` into `desktop/server`.
2. Create a virtual environment and install dependencies:
   ```bash
   python -m venv venv
   source venv/bin/activate        # on Windows: venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. Set which project folder you want to browse from your phone.
   **This is required** - without it, the server only shows files from `desktop/server/`:
   ```bash
   # Linux/Mac:
   export MC_PROJECT_ROOT="/path/to/your/actual/project"

   # Windows PowerShell:
   $env:MC_PROJECT_ROOT = "C:\path\to\your\project"
   ```
4. Run the server:
   ```bash
   python main.py
   ```
   **Windows quick-start (all-in-one):**
   ```powershell
   cd desktop\server
   venv\Scripts\activate
   $env:MC_PROJECT_ROOT = "C:\Users\krish\OneDrive\Desktop\mobile-controller"
   python main.py
   ```
5. Confirm it works locally first:
   ```bash
   curl http://localhost:8000/health
   ```
   You should see `{"status":"ok","project_root":"..."}`.

## Step 2: Find your laptop's Tailscale IP

On your laptop, run:
```bash
tailscale ip -4
```
This prints something like `100.101.102.103`. That's the address your phone
will use - it works over Tailscale from anywhere, not just your home Wi-Fi.

Test it from your phone's browser first, before touching Flutter:
```
http://100.101.102.103:8000/health
```
If that loads in your phone's browser, the hard part (networking) is done.

## Step 3: Set up the Flutter app

You don't need to write a Flutter project from scratch - scaffold one with
the Flutter CLI, then drop in the two files provided:

```bash
cd mobile-controller/mobile
flutter create flutter_app_tmp
```

Then:
1. Copy `flutter_app_tmp/android` and `flutter_app_tmp/ios` folders into `flutter_app/` (these are the native scaffolds Flutter generates - you need them, they're just not worth hand-writing).
2. Replace `flutter_app_tmp/pubspec.yaml` with the one provided here.
3. Replace `flutter_app_tmp/lib/main.dart` with the one provided here.
4. Delete `flutter_app_tmp`.

Then:
```bash
cd flutter_app
flutter pub get
flutter run
```
Pick your Android phone as the target device (enable USB debugging, or use
`flutter run -d <device-id>` if you have multiple devices connected).

## Step 4: Use it

1. In the app, enter `http://<your-tailscale-ip>:8000` in the server field.
2. Tap **Connect & list files** - you should see your project's files.
3. Tap a file - you should see its content.
4. Type a prompt, tap **Send prompt** - you'll get the placeholder AI
   response for now (see below to make it real).

## Step 5: Wire up a real AI response

Open `desktop/server/main.py`, find the `call_ai()` function, and replace
the placeholder with a real call - the commented-out Anthropic example is
ready to uncomment. Add your API key as an environment variable:
```bash
export ANTHROPIC_API_KEY="sk-ant-..."
```
Uncomment `anthropic==0.39.0` in `requirements.txt`, `pip install -r requirements.txt`
again, and restart the server.

## Secrets

The server refuses to start until `MC_API_TOKEN` is set. Put it in `desktop/server/.env` (see `.env.example`). Never commit `.env`, `device_token.json`, `api_keys.json`, or `firebase-service-account.json`.

## What's intentionally missing right now

- **Token is a shared secret, not user accounts** - anyone who has `MC_API_TOKEN` can use the server, including the terminal WebSocket. Do not leave it on a shared network.
- **No file writing / diffs yet** - the prompt endpoint only reads and
  returns text. Diff generation and accept/reject is Phase 3.
- **No WebSocket** - everything is plain HTTP request/response for now.
  Fine for proving the concept; switch to WebSocket in Phase 4 for a
  non-frozen UI during longer AI calls.

## Once this works

Come back and we'll build Phase 3: turning the AI response into a real
diff, with Accept/Reject buttons that actually write the file.
