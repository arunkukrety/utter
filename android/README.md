# Utter for Android

A floating mic for any app: it shows up while a keyboard is open; tap it, speak, tap the tick, and the text is typed
into the box you were in. Same server and protocol as the desktop app (Ogg Opus over the WebSocket, then "end").

- `MainActivity.kt`: setup (key, mic, show over other apps, the typing service), then home: floating mic on/off,
  try it, recent dictations, settings.
- `UtterService.kt`: the floating mic and the recording pill (a microphone foreground service).
- `TypeService.kt`: an accessibility service with two jobs only: report where the keyboard is, and put the text into
  the focused text box.
- `Core.kt`: preferences, the recorder (MediaRecorder straight to Ogg Opus) and the server call (OkHttp WebSocket).
- `Views.kt`: the logo, the bubble and the pill, drawn by hand.

No AndroidX and one library (OkHttp), so the APK stays small. Android 10 or newer.

Built by `.github/workflows/android.yml`; the APK is on the `android-latest` pre-release.

Installing a build from outside the Play Store: Android 13+ greys out the accessibility switch for such apps until you
open App info for Utter, tap ⋮, and choose Allow restricted settings.
