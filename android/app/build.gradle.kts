plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "app.utter"
    compileSdk = 35

    defaultConfig {
        applicationId = "app.utter"
        minSdk = 29 // Android 10: the first with Ogg Opus recording, the format the Utter server takes
        targetSdk = 35
        versionCode = (System.getenv("GITHUB_RUN_NUMBER") ?: "1").toInt()
        versionName = "0.1." + (System.getenv("GITHUB_RUN_NUMBER") ?: "0")
    }

    signingConfigs {
        create("release") {
            // CI writes the key from a repository secret; without it the build falls back to the debug key
            val path = System.getenv("UTTER_KEYSTORE")
            if (path != null && file(path).exists()) {
                storeFile = file(path)
                storePassword = System.getenv("UTTER_KEYSTORE_PASSWORD")
                keyAlias = "utter"
                keyPassword = System.getenv("UTTER_KEYSTORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = if (System.getenv("UTTER_KEYSTORE") != null) signingConfigs.getByName("release")
                            else signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    packaging { resources { excludes += setOf("META-INF/**", "kotlin/**", "**.kotlin_builtins", "DebugProbesKt.bin") } }
}

dependencies {
    implementation("com.squareup.okhttp3:okhttp:4.12.0") // the WebSocket to the Utter server; the app's only library
}
