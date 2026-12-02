[app]
title = PRINCE AI
package.name = princeai
package.domain = org.prince
source.dir = .
source.include_exts = py,png,jpg,ttf,json
source.exclude_dirs = tests,bin,.github,.buildozer
version = 1.0.0
requirements = python3,kivy==2.3.0,requests,urllib3,charset-normalizer,idna,certifi,beautifulsoup4,soupsieve,typing_extensions
orientation = portrait
fullscreen = 0
android.permissions = INTERNET,ACCESS_NETWORK_STATE,WRITE_EXTERNAL_STORAGE
android.api = 33
android.minapi = 24
android.archs = arm64-v8a
android.accept_sdk_license = True

[buildozer]
log_level = 2
warn_on_root = 1
