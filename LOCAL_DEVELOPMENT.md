# Run Akura on your PC and Android emulator

This folder is the Django backend. The Flutter app is at
`C:\Users\Saranga\Documents\Akura ED Front end\exam_podda`.
Python, Flutter 3.47.9, the Android SDK, and the `Pixel_10_Pro_Exam_Podda` emulator
are already installed on this PC. Docker and a domain are not needed for local testing.

## 1. Start the backend

Open PowerShell in this folder:

```powershell
cd 'C:\Users\Saranga\Documents\Akura ED'
.\scripts\start_local.ps1
```

The script uses the installed Python environment, checks Django, applies the local
migrations, creates sample accounts and a lesson, then starts port 8000.
Keep this terminal open. Press **Ctrl+C** to stop it.

The backend was left running in the background during this setup. To switch to the
foreground terminal above, stop it first with `.\scripts\stop_local.ps1`.
You can also run it in the background yourself:

```powershell
.\scripts\start_local.ps1 -Background
.\scripts\stop_local.ps1
```

Background mode writes logs to `.local\backend.stdout.log` and
`.local\backend.stderr.log`. It needs a restart after Python changes.

If packages need installing after you change `requirements.txt`, run:

```powershell
.\scripts\start_local.ps1 -InstallDependencies
```

To prepare the database without starting the server:

```powershell
.\scripts\start_local.ps1 -SetupOnly
```

If PowerShell blocks a script, run that script with a one-process policy override:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start_local.ps1
```

Use the same `powershell -NoProfile -ExecutionPolicy Bypass -File` prefix for the
other scripts if needed.

Open these addresses in your PC browser:

| Page | Address |
| --- | --- |
| Website | http://127.0.0.1:8000/ |
| Custom admin | http://127.0.0.1:8000/custom-admin/login/ |
| Django admin | http://127.0.0.1:8000/django-admin/ |
| Public API check | http://127.0.0.1:8000/api/subscriptions/plan/ |

## 2. Start the Android app

Open a **second** PowerShell terminal in the backend folder:

```powershell
cd 'C:\Users\Saranga\Documents\Akura ED'
.\scripts\run_local_app.ps1
```

This checks the backend, starts the project emulator if needed, and builds and
launches the Android debug app using your PC's API. The debug package is
`com.akura.examPodda.dev`, so it can coexist with the release app.
The first build can take a few minutes. Internet access may be needed for build
dependencies even though the backend runs on your PC.

The address matters:

| Where you are connecting from | Backend address |
| --- | --- |
| Browser on your PC | `http://127.0.0.1:8000/` |
| Android emulator | `http://10.0.2.2:8000/` |
| Flutter API setting in the emulator | `http://10.0.2.2:8000/api/` |

Inside the emulator, `localhost` means the emulator itself. Android's special
`10.0.2.2` address reaches the PC. The debug manifest permits HTTP for development.

If you prefer the individual Flutter commands:

```powershell
cd 'C:\Users\Saranga\Documents\Akura ED Front end\exam_podda'
flutter emulators --launch Pixel_10_Pro_Exam_Podda
flutter devices
.\scripts\run_android.ps1 --debug --dart-define=APP_PREVIEW=false --dart-define=API_BASE_URL=http://10.0.2.2:8000/api/
```

The backend wrapper also sets the privacy, terms, and support links to the local website.

## 3. Sign in and test

On the app login screen, select **Use my existing username**. If an older test
session is signed in, sign out first.

| Use | Username | Initial password |
| --- | --- | --- |
| Student app | `localstudent` | `AkuraLocal123!` |
| Browser admin | `localadmin` | `AkuraLocal123!` |

These are local sample accounts. The student has a manually granted 30-day access
period, with provider registration and renewal disabled. Starting the backend again
extends that local period and keeps your lesson progress and any changed passwords.

Try the `[LOCAL TEST] Mathematics` subject and `Basic arithmetic (local test)` lesson.
It contains seven regular questions and cards, plus three exclusive questions and cards for a 3-day study streak. Test signing in, downloading content,
answering a test, rating flashcards, and checking XP, Energy, progress, and the garden.
Use the browser admin to add your own content.

Work on `development/student-engagement` in both projects. Tests earn XP for the
leaderboard; flashcard reviews earn Energy for the tree. Ten accepted reviews earn
one Energy, and spending one Energy grows the monthly tree by one level. Daily
study streaks count either activity. Teachers can mark questions and cards as
exclusive 3-day streak rewards in either admin interface. These rewards appear
automatically in eligible lessons, with up to three extra items per session.

This is normal app mode connected to Django. `APP_PREVIEW=true` uses the app's
standalone sample preview and disables API requests, so leave it false for backend tests.

Real SMS, Ideamart OTP, billing, and legacy MongoDB access are disabled in local
settings. The sample access period lets you test learning without making a payment.
Real provider behaviour needs its approved test setup; `000000` only works in the
standalone design preview. The automated subscription tests use mocked provider responses.

## 4. Make changes and run again

* Django's foreground development server reloads Python changes automatically.
* In the Flutter terminal, press **r** for hot reload. On this toolchain, if **R**
  reports that the native preferences instance is missing, stop Flutter and run
  the app again; a fresh launch restores the native plugin registration.
* Press **q** to stop Flutter. This leaves the installed app on the emulator.
* When you change a server URL or another `--dart-define`, stop and run Flutter again.
* After adding or changing database models, create migrations with local settings,
  review the migration file, then restart the backend script to apply them.

```powershell
.\.venv-codex\Scripts\python.exe manage.py makemigrations --settings=backend.local_settings
.\.venv-codex\Scripts\python.exe manage.py test subscriptions users learning.test_study --settings=backend.local_settings --noinput
```

If the script created `.venv` on another PC, use `.venv\Scripts\python.exe` instead.

Your local database is `.local\development.sqlite3`; new local uploads are in
`.local\media`. `.local` is ignored by Git and excluded from the Docker build.
The startup scripts select `backend.local_settings` explicitly. The existing server
deployment continues to select `backend.settings`.

An empty local database cannot recreate your server's users, courses, or uploaded
files while the server is offline. Use the sample lesson now. When a backup is
available, import a separate test copy and copy its uploaded media into local storage.

## Troubleshooting

* **Port 8000 is already in use:** a backend may already be running. Check the public
  API address in your browser. Stop its terminal with Ctrl+C before starting another.
  For the background backend started during this setup, use `.\scripts\stop_local.ps1`.
* **App cannot reach the backend:** check the PC's public API address first, then
  `http://10.0.2.2:8000/api/subscriptions/plan/` in the emulator browser. Rebuild with
  the local wrapper so the API address and debug HTTP permission are applied.
* **Login or an old cached session fails:** sign out and use `localstudent` through
  **Use my existing username**. Server account credentials belong to the separate
  server database.
* **Emulator has too little storage:** select `Pixel_10_Pro_Exam_Podda`; the original
  `Pixel_10_Pro` profile previously ran out of storage.
* **Missing Flutter packages:** run the app's existing
  `.\scripts\get_android_packages.ps1` from its Flutter folder, then retry.

## Later: a separate development server and domain

`dev.akuraedu.com` can be a staging environment: a separate running backend and
database where you test a selected code version before updating the live server.
A subdomain alone does not create that separation. If you control `akuraedu.com`,
you can add its `dev` DNS record without buying another domain.

1. Create a separate VPS and clone this repository there. Choose a development
   branch, tag, or commit. Your current pending changes are uncommitted; commit and
   push the intended files before a remote server can fetch them. Your PC can test
   those changes immediately.
2. Create separate staging database credentials, a Django secret key, media storage,
   and provider settings. Keep real billing disabled until test credentials and
   provider callbacks are provisioned. Use a test dataset or a sanitised backup.
3. On that VPS, install Docker and Compose if you want to use this project's existing
   deployment. Prepare `.env` from `.env.example` with the new staging values,
   `DEBUG=False`, and `DB_HOST=db`. The `web` service binds to loopback port 8000.
4. Before using the Compose deployment, make its startup apply reviewed migrations
   with `migrate`, removing automatic `makemigrations` from startup. Set the staging
   hostname in `ALLOWED_HOSTS`, and add `https://dev.akuraedu.com` to
   `CSRF_TRUSTED_ORIGINS` for browser admin forms. These deployment changes have not
   been applied as part of the PC setup.
5. Point a DNS **A** record named `dev` to the new VPS IPv4 address. Configure Nginx
   on that VPS to serve `dev.akuraedu.com`, proxy Django to `127.0.0.1:8000`, and serve
   the uploaded media from the staging volume. Obtain an HTTPS certificate, for
   example with Let's Encrypt. Open ports 80 and 443 in the VPS firewall.
6. Build or run a test app with
   `--dart-define=API_BASE_URL=https://dev.akuraedu.com/api/`, plus matching privacy,
   terms, and support URL defines. Keep this app using the staging backend while you
   check login, migrations, lessons, and any provider integration.

Pushing to GitHub stores code. Updating your PC or staging server requires pulling
that code and restarting/rebuilding, unless you separately configure an automatic
deployment workflow. A running GitHub push deployment on your live server does not
automatically configure the new staging server.
