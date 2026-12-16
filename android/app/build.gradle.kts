// Copyright © 2026 Danele Murua
// SPDX-License-Identifier: MIT
plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val releaseKeystore: String? = System.getenv("ESPORGA_KEYSTORE")

android {
    namespace = "dev.onniehex.esporga.agent"
    compileSdk = 37

    defaultConfig {
        applicationId = "dev.onniehex.esporga.agent"
        minSdk = 29
        targetSdk = 33
        versionCode = (project.findProperty("agentVersionCode") as String?)?.toInt() ?: 1
        versionName = (project.findProperty("agentVersionName") as String?) ?: "0.1.0"
        buildConfigField("String", "SERVER_URL", "\"${project.findProperty("serverUrl") ?: ""}\"")
        ndk { abiFilters += ((project.findProperty("abis") as String?) ?: "arm64-v8a").split(",") }
        manifestPlaceholders["cleartext"] = (project.findProperty("cleartext") as String?) ?: "false"
    }

    signingConfigs {
        if (releaseKeystore != null) {
            create("release") {
                storeFile = file(releaseKeystore)
                storePassword = System.getenv("ESPORGA_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("ESPORGA_KEY_ALIAS") ?: "esporga"
                keyPassword = System.getenv("ESPORGA_KEY_PASSWORD") ?: System.getenv("ESPORGA_KEYSTORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            if (releaseKeystore != null) signingConfig = signingConfigs.getByName("release")
        }
    }

    buildFeatures { buildConfig = true }

    packaging { jniLibs { useLegacyPackaging = true } }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}

dependencies {
    implementation("io.airlift:aircompressor:0.27")
}
