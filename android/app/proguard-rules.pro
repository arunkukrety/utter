# OkHttp ships its own rules. Keep the services the system starts by name.
-keep class app.utter.TypeService
-keep class app.utter.UtterService
-dontwarn org.conscrypt.**
-dontwarn org.bouncycastle.**
-dontwarn org.openjsse.**
