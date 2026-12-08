package com.clipsync

import java.net.URI

object RelayAddress {
    const val DEFAULT = "wss://serv.everything-clipboard.com"
    const val PREF_CUSTOM_SERVER = "custom_server_url"

    fun isOfficial(value: String): Boolean {
        val host = runCatching { URI(value.trim()).host }.getOrNull() ?: return false
        return host.equals("serv.everything-clipboard.com", true) ||
            host.equals("serv.everything-clipboard.online", true)
    }

    fun effective(prefs: android.content.SharedPreferences, paid: Boolean = true): String {
        val raw = prefs.getString("server_url", "")?.trim().orEmpty()
        val normalized = if (raw.isEmpty()) "" else runCatching { normalize(raw) }.getOrDefault(raw)
        if (!paid) {
            return if (normalized.isNotEmpty() && !isOfficial(normalized)) normalized else ""
        }
        return if (prefs.getBoolean(PREF_CUSTOM_SERVER, false)) normalized else DEFAULT
    }

    fun normalize(value: String): String {
        val uri = URI(value.trim())
        require(uri.scheme == "ws" || uri.scheme == "wss") { "Use a ws:// or wss:// server address." }
        require(!uri.host.isNullOrBlank() && uri.rawUserInfo == null && uri.rawQuery == null && uri.rawFragment == null) {
            "Enter a server address without a login, query or fragment."
        }
        // The website domain was mistakenly used as the relay address. Only this
        // exact first-party typo is migrated; custom/self-hosted URLs are retained.
        if (uri.host.equals("serv.everything-clipboard.online", true) &&
            uri.port == -1 && (uri.path.isNullOrEmpty() || uri.path == "/")) return DEFAULT
        return value.trim().trimEnd('/')
    }
}
