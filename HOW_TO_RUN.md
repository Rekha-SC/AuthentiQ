# How to open AuthentiQ on localhost (Windows)

AuthentiQ needs **two PowerShell terminals open at the same time**: one for the platform, one for the website.

- First time on this computer: do Part A, then Part B.
- Already set up: go straight to Part B.

## Part A: first-time setup (once per computer)

You need Python 3 and an internet connection.

1. Open the project folder in File Explorer, click the address bar, type `powershell` and press Enter.

2. Create a virtual environment and install the packages (PyTorch is a large download):

   ```powershell
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

3. Create the demo data, keys and logins. **Only do this if the `data` folder has no `authentiq.db` yet:**

   ```powershell
   .venv\Scripts\python.exe rebuild_all.py
   ```

   Type `yes` when asked. Wait for `All steps rebuilt and checked.`

   > **Warning:** this deletes everything in `data` except the trained model, then makes new data and new passwords.
   > Do not run it again just to open the website.

## Part B: open the website (every time)

**Terminal 1: start the platform.** Open PowerShell in the project folder and run:

```powershell
.venv\Scripts\python.exe run_platform.py
```

Wait for `AuthentiQ platform running:` and leave this terminal open. It can take 30 seconds or more, with nothing on screen at first.

**Terminal 2: start the website.** Open a second PowerShell in the same folder and run:

```powershell
.venv\Scripts\python.exe -m streamlit run portal_app.py --server.address localhost
```

**Open the website:** http://localhost:8501 (it normally opens by itself).

If you installed the packages without a virtual environment, use `python` in place of `.venv\Scripts\python.exe`.

## Log in

- Email: `hr@vlx.example.com`
- Password: in `data\authentiq_secrets\demo_hr_accounts.json` on your computer. It is never uploaded to GitHub.

To see candidates to try, with their ID, PAN, mobile, genuine letter and forged letter:

```powershell
.venv\Scripts\python.exe show_portal_examples.py
```

## Try a check

1. **HR:** on *Consent requests*, enter the candidate's AuthentiQ ID, any hiring reference, their mobile and any email. Click **Send consent request**.
2. **Candidate:** click **Open candidate page (demo)**, enter the consent ID and click **Send me a code**. Click **Refresh inbox**, type the code and click **Approve check**.
3. **HR:** go back to the HR portal, open *Verify a letter*, choose the consent, enter the PAN, upload the letter and click **Verify**.

Each consent works once, so send a new request for every letter.

## Addresses

| Address | What it is |
|---|---|
| http://localhost:8501 | The website: **open this one** |
| http://127.0.0.1:8001/docs | Portal backend (BFF) |
| http://127.0.0.1:8000/docs | API gateway |
| http://127.0.0.1:8101/docs to 8103/docs | The three employer APIs |

These addresses work only on the computer running AuthentiQ. `--server.address localhost` keeps the website off your Wi-Fi network, so keep it in the command.

## Stop

Press **Ctrl + C** in both terminals.

## If something goes wrong

| Problem | What to do |
|---|---|
| The browser says the site can't be reached | Check that Terminal 2 is still running. |
| The website opens but login or checks fail to connect | Check that Terminal 1 is still running. |
| `No module named ...` | Run the `pip install` command from Part A again. |
| `Servers did not start` | The computer was slow to start them. Run the Terminal 1 command again. If it repeats, check for an older copy still running. |
| A port is already in use | An older copy is still running. Press Ctrl + C in its terminal, then start again. |
| The website opens on 8502 | Port 8501 was busy. Use the address shown in Terminal 2. |
| Terminal 1 says `tamper CNN not trained yet (no heatmaps)` | Usually PyTorch is not installed. Run the `pip install` command from Part A. Field checks still work without it. |
| `HR reports by template` | This is normal. No API key is needed for the demo. |
