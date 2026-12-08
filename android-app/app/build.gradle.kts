plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.clipsync"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.clipsync"
        minSdk = 26
        targetSdk = 36
        versionCode = 16
        versionName = "2.0-rc.1"
        testInstrumentationRunner = "com.clipsync.PrivacyFlowInstrumentation"
        // Account + Google Play Billing backend (the website) and its public web OAuth client.
        buildConfigField("String", "API_BASE_URL", "\"https://www.everything-clipboard.com\"")
        buildConfigField("String", "GOOGLE_WEB_CLIENT_ID",
            "\"617545496431-hvj85ktgnt6cdd4dum4mjv7iaq6sml69.apps.googleusercontent.com\"")
    }

    signingConfigs {
        create("release") {
            storeFile = System.getenv("CLIPSYNC_STORE_FILE")?.let { file(it) }
            storePassword = System.getenv("CLIPSYNC_STORE_PASSWORD")
            keyAlias = System.getenv("CLIPSYNC_KEY_ALIAS")
            keyPassword = System.getenv("CLIPSYNC_KEY_PASSWORD")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            signingConfig = signingConfigs.getByName("release")
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        buildConfig = true
    }
}

// Never silently produce an unsigned release when private credentials are absent.
gradle.taskGraph.whenReady {
    if (allTasks.any { it.project == project && it.name.contains("Release") } &&
        listOf("CLIPSYNC_STORE_FILE", "CLIPSYNC_STORE_PASSWORD", "CLIPSYNC_KEY_ALIAS", "CLIPSYNC_KEY_PASSWORD")
            .any { System.getenv(it).isNullOrBlank() }) {
        throw GradleException("Release signing is missing. Run build-release.ps1; see RELEASE_SIGNING.md.")
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.12.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("androidx.credentials:credentials:1.3.0")
    implementation("androidx.credentials:credentials-play-services-auth:1.3.0") {
        // Only Google ID token sign-in is used; strip unused phone-hint/SMS SDK.
        exclude(group = "com.google.android.gms", module = "play-services-auth-api-phone")
    }
    implementation("com.google.android.libraries.identity.googleid:googleid:1.1.1")
    implementation("com.android.billingclient:billing:8.0.0")
}
