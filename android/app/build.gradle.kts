plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

android {
    namespace = "io.github.phonelock.android"
    compileSdk = 36

    val appVersionName = System.getenv("PHONELOCK_VERSION") ?: "1.0.7"
    val appVersionCode = (System.getenv("PHONELOCK_VERSION_CODE") ?: "1").toInt()
    val releaseKeystorePath = System.getenv("PHONELOCK_KEYSTORE_FILE")

    signingConfigs {
        if (!releaseKeystorePath.isNullOrBlank()) {
            create("release") {
                storeFile = file(releaseKeystorePath)
                storePassword = System.getenv("PHONELOCK_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("PHONELOCK_KEY_ALIAS")
                keyPassword = System.getenv("PHONELOCK_KEY_PASSWORD")
            }
        }
    }

    defaultConfig {
        applicationId = "io.github.phonelock.android"
        minSdk = 26
        targetSdk = 36
        versionCode = appVersionCode
        versionName = appVersionName
    }

    buildTypes {
        release {
            signingConfig = signingConfigs.findByName("release")
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlin {
        compilerOptions {
            jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
        }
    }

    buildFeatures {
        compose = true
    }

    testOptions {
        unitTests {
            isReturnDefaultValues = true
        }
    }

    sourceSets {
        getByName("test") {
            // Share the protocol test vectors in place; do not keep a second copy in the app.
            resources.srcDir(rootProject.file("../protocol"))
        }
    }

    packaging {
        jniLibs {
            useLegacyPackaging = true
        }
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
}

dependencies {
    implementation(platform("androidx.compose:compose-bom:2025.10.01"))
    implementation("androidx.core:core-ktx:1.17.0")
    implementation("androidx.activity:activity-compose:1.11.0")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.9.4")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")
    implementation("com.flyfishxu:kadb:1.3.0")

    testImplementation("junit:junit:4.13.2")
    // Real org.json for local JVM tests (the android.jar stub throws "Stub!").
    testImplementation("org.json:json:20250517")
}
