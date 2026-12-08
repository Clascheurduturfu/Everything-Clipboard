package com.clipsync

import android.Manifest
import android.animation.ValueAnimator
import android.app.Activity
import android.app.AlertDialog
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.os.Build
import android.os.Bundle
import android.provider.MediaStore
import android.provider.Settings
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.ImageView
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat

class MainActivity : Activity() {

    companion object {
        private const val REQUEST_POST_NOTIFICATIONS = 1001
        private const val REQUEST_PICK_IMAGE = 1002
    }

    private var startServiceAfterNotificationPrompt = false
    private var pendingServiceAction: String? = null
    private lateinit var tvStatusTitle: TextView
    private lateinit var tvStatus: TextView
    private lateinit var statusDot: View
    private lateinit var statusHalo: View
    private lateinit var lastReceivedGroup: View
    private lateinit var tvLastReceivedFrom: TextView
    private lateinit var tvLastReceived: TextView
    private lateinit var ivLastImage: ImageView
    private lateinit var switchService: Switch
    private lateinit var switchSendNotificationAction: Switch
    private lateinit var editDeviceName: EditText
    private lateinit var editServerUrl: EditText
    private lateinit var editSecretKey: EditText
    private lateinit var switchCustomServer: Switch
    private lateinit var ivAccountPlaceholder: ImageView
    private lateinit var accountDot: View
    private var pulse: ValueAnimator? = null
    private var consentDialog: AlertDialog? = null
    private var accountDialog: AlertDialog? = null
    private var returningFromPrivacy = false
    private var refreshingPrivacyControls = false
    private var billing: PlayBilling? = null
    private var playPrice: String? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        // API 36 enforces edge-to-edge; keep controls clear of bars, cutouts and IME.
        val content = findViewById<android.view.ViewGroup>(android.R.id.content).getChildAt(0)
        ViewCompat.setOnApplyWindowInsetsListener(content) { view, insets ->
            val safe = insets.getInsets(
                WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout() or
                    WindowInsetsCompat.Type.ime()
            )
            view.setPadding(safe.left, safe.top, safe.right, safe.bottom)
            insets
        }
        ViewCompat.requestApplyInsets(content)

        editDeviceName = findViewById(R.id.editDeviceName)
        editServerUrl = findViewById(R.id.editServerUrl)
        editSecretKey = findViewById(R.id.editSecretKey)
        switchService = findViewById(R.id.switchService)
        switchSendNotificationAction = findViewById(R.id.switchSendNotificationAction)
        tvStatusTitle = findViewById(R.id.tvStatusTitle)
        tvStatus = findViewById(R.id.tvStatus)
        statusDot = findViewById(R.id.statusDot)
        statusHalo = findViewById(R.id.statusHalo)
        lastReceivedGroup = findViewById(R.id.lastReceivedGroup)
        tvLastReceivedFrom = findViewById(R.id.tvLastReceivedFrom)
        tvLastReceived = findViewById(R.id.tvLastReceived)
        ivLastImage = findViewById(R.id.ivLastImage)
        findViewById<TextView>(R.id.tvVersion).text =
            getString(R.string.app_version_label, BuildConfig.VERSION_NAME, BuildConfig.VERSION_CODE)
        setupAccount()

        // Load saved prefs
        val prefs = getSharedPreferences("clipsync_prefs", Context.MODE_PRIVATE)
        editDeviceName.setText(prefs.getString("device_name", "Android Phone"))
        editSecretKey.setText(prefs.getString("secret_key", ""))
        switchCustomServer = findViewById(R.id.switchCustomServer)
        refreshServerControls()
        switchCustomServer.setOnCheckedChangeListener { _, checked ->
            if (refreshingPrivacyControls) return@setOnCheckedChangeListener
            if (!Account.isPaid(this)) {
                refreshingPrivacyControls = true
                switchCustomServer.isChecked = true
                refreshingPrivacyControls = false
                updateServerVisibility()
                Toast.makeText(this, R.string.official_relay_locked, Toast.LENGTH_LONG).show()
                return@setOnCheckedChangeListener
            }
            prefs.edit().putBoolean(RelayAddress.PREF_CUSTOM_SERVER, checked).apply()
            updateServerVisibility()
            if (PrivacyConsent.isGranted(this) && hasUsableSettings()) {
                startClipSyncServiceWithPermissionPrompt(ClipSyncService.ACTION_APP_OPENED)
            }
        }
        val reveal = findViewById<android.widget.ImageButton>(R.id.btnRevealKey)
        reveal.setOnClickListener {
            val showing = editSecretKey.transformationMethod is android.text.method.PasswordTransformationMethod
            editSecretKey.transformationMethod = if (showing) null else android.text.method.PasswordTransformationMethod.getInstance()
            editSecretKey.setSelection(editSecretKey.text.length)
            reveal.setImageResource(if (showing) R.drawable.ic_visibility_off else R.drawable.ic_visibility)
            reveal.contentDescription = getString(if (showing) R.string.hide_key else R.string.show_key)
        }
        findViewById<Button>(R.id.btnGenerateKey).setOnClickListener {
            val generate = {
                val bytes = ByteArray(48).also { java.security.SecureRandom().nextBytes(it) }
                editSecretKey.setText(android.util.Base64.encodeToString(bytes,
                    android.util.Base64.URL_SAFE or android.util.Base64.NO_WRAP or android.util.Base64.NO_PADDING))
                Toast.makeText(this, "New key ready. Share it with your devices, then Save & Connect.", Toast.LENGTH_LONG).show()
            }
            if (editSecretKey.text.isEmpty()) generate() else {
                AlertDialog.Builder(this).setTitle("Generate a new key?")
                    .setMessage("This replaces the key in this form. Your other devices will need the new key after you save.")
                    .setPositiveButton("Generate") { _, _ -> generate() }.setNegativeButton("Cancel", null).show()
            }
        }
        findViewById<Button>(R.id.btnShareKey).setOnClickListener {
            val key = editSecretKey.text.toString().trim()
            if (key.isEmpty()) Toast.makeText(this, "Enter or generate a key first", Toast.LENGTH_SHORT).show()
            else startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).apply {
                type = "text/plain"
                putExtra(Intent.EXTRA_TEXT, key)
            }, "Share secret key with a trusted device"))
        }
        switchSendNotificationAction.isChecked =
            prefs.getBoolean(
                ClipSyncService.PREF_SHOW_SEND_NOTIFICATION_ACTION,
                ClipSyncService.DEFAULT_SHOW_SEND_NOTIFICATION_ACTION,
            )

        val switchSyncImages = findViewById<Switch>(R.id.switchSyncImages)
        val switchImagesWifiOnly = findViewById<Switch>(R.id.switchImagesWifiOnly)
        switchSyncImages.isChecked = prefs.getBoolean(ClipSyncService.PREF_SYNC_IMAGES, true)
        switchImagesWifiOnly.isChecked = prefs.getBoolean(ClipSyncService.PREF_IMAGES_WIFI_ONLY, true)
        switchImagesWifiOnly.isEnabled = switchSyncImages.isChecked
        switchSyncImages.setOnCheckedChangeListener { _, isChecked ->
            prefs.edit().putBoolean(ClipSyncService.PREF_SYNC_IMAGES, isChecked).apply()
            switchImagesWifiOnly.isEnabled = isChecked
        }
        switchImagesWifiOnly.setOnCheckedChangeListener { _, isChecked ->
            prefs.edit().putBoolean(ClipSyncService.PREF_IMAGES_WIFI_ONLY, isChecked).apply()
        }

        // This toggle means "keep ClipSync alive after the app closes".
        switchService.isChecked =
            prefs.getBoolean(ClipSyncService.PREF_RUN_IN_BACKGROUND, ClipSyncService.DEFAULT_RUN_IN_BACKGROUND)

        findViewById<Button>(R.id.btnSave).setOnClickListener {
            val paid = Account.isPaid(this)
            val useCustomServer = !paid || switchCustomServer.isChecked
            val url = if (useCustomServer) {
                val raw = editServerUrl.text.toString().trim()
                if (raw.isEmpty()) {
                    editServerUrl.error = if (paid) "Use a valid ws:// or wss:// server address."
                    else getString(R.string.official_relay_locked)
                    return@setOnClickListener
                }
                val parsed = try {
                    RelayAddress.normalize(raw)
                } catch (_: Exception) {
                    editServerUrl.error = "Use a valid ws:// or wss:// server address."
                    return@setOnClickListener
                }
                if (!paid && RelayAddress.isOfficial(parsed)) {
                    editServerUrl.error = getString(R.string.official_relay_locked)
                    return@setOnClickListener
                }
                parsed
            } else {
                RelayAddress.DEFAULT
            }
            val key = editSecretKey.text.toString().trim()
            val name = editDeviceName.text.toString().trim()

            if (key.isEmpty()) {
                Toast.makeText(this, "Secret Key is required!", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }

            val editor = prefs.edit()
                .putString("device_name", name)
                .putString("secret_key", key)
            if (useCustomServer) {
                editor.putString("server_url", url)
                editor.putBoolean(RelayAddress.PREF_CUSTOM_SERVER, true)
                editServerUrl.setText(url)
            } else {
                editor.putBoolean(RelayAddress.PREF_CUSTOM_SERVER, false)
            }
            editor.apply()

            Toast.makeText(this, "Settings saved", Toast.LENGTH_SHORT).show()
            startClipSyncServiceWithPermissionPrompt(ClipSyncService.ACTION_APP_OPENED)
        }

        findViewById<Button>(R.id.btnSendClipboard).setOnClickListener { sendClipboardNow() }
        findViewById<Button>(R.id.btnSendImage).setOnClickListener { pickAndSendImage() }
        findViewById<Button>(R.id.btnCopyLast).setOnClickListener { copyLastReceived() }
        findViewById<Button>(R.id.btnDownloadApps).setOnClickListener {
            openExternalUrl("${BuildConfig.API_BASE_URL}/account")
        }

        switchSendNotificationAction.setOnCheckedChangeListener { _, isChecked ->
            if (refreshingPrivacyControls) return@setOnCheckedChangeListener
            prefs.edit()
                .putBoolean(ClipSyncService.PREF_SHOW_SEND_NOTIFICATION_ACTION, isChecked)
                .apply()

            if (hasUsableSettings()) {
                startClipSyncServiceWithPermissionPrompt(ClipSyncService.ACTION_REFRESH_NOTIFICATION)
            } else if (isChecked) {
                requestNotificationPermissionIfNeeded()
            }
        }

        switchService.setOnCheckedChangeListener { _, isChecked ->
            if (refreshingPrivacyControls) return@setOnCheckedChangeListener
            prefs.edit().putBoolean(ClipSyncService.PREF_RUN_IN_BACKGROUND, isChecked).apply()
            if (isChecked) {
                if (hasUsableSettings()) {
                    startClipSyncServiceWithPermissionPrompt(ClipSyncService.ACTION_APP_OPENED)
                } else {
                    requestNotificationPermissionIfNeeded()
                }
            } else {
                if (hasUsableSettings()) {
                    startClipSyncServiceWithPermissionPrompt(ClipSyncService.ACTION_REFRESH_NOTIFICATION)
                } else {
                    stopClipSyncService()
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        ClipState.setListener { render() }
        if (returningFromPrivacy) {
            returningFromPrivacy = false
            val prefs = getSharedPreferences("clipsync_prefs", MODE_PRIVATE)
            editDeviceName.setText(prefs.getString("device_name", "Android Phone"))
            editSecretKey.setText(prefs.getString("secret_key", ""))
            refreshServerControls()
        }
        val saved = getSharedPreferences("clipsync_prefs", MODE_PRIVATE)
        refreshingPrivacyControls = true
        switchService.isChecked = saved.getBoolean(
            ClipSyncService.PREF_RUN_IN_BACKGROUND,
            ClipSyncService.DEFAULT_RUN_IN_BACKGROUND,
        )
        switchSendNotificationAction.isChecked = saved.getBoolean(
            ClipSyncService.PREF_SHOW_SEND_NOTIFICATION_ACTION,
            ClipSyncService.DEFAULT_SHOW_SEND_NOTIFICATION_ACTION,
        )
        refreshingPrivacyControls = false
        if (hasUsableSettings() && ClipSyncSender.hasUsableSettings(this) && PrivacyConsent.isGranted(this)) {
            startClipSyncServiceWithPermissionPrompt(ClipSyncService.ACTION_APP_OPENED)
        }
        renderAccount()
        render()
        // Gentle weekly re-check; offline keeps the cached answer.
        Account.refresh(this) { onPaidStateChanged() }
    }

    override fun onDestroy() {
        accountDialog?.dismiss()
        consentDialog?.dismiss()
        billing?.stop()
        super.onDestroy()
    }

    private fun setupAccount() {
        ivAccountPlaceholder = findViewById(R.id.ivAccountPlaceholder)
        accountDot = findViewById(R.id.accountDot)
        findViewById<View>(R.id.btnAccount).setOnClickListener { showAccountDialog() }
        findViewById<Button>(R.id.btnCardSignIn).setOnClickListener { triggerSignIn(it as Button) }
        findViewById<Button>(R.id.btnCardBuy).setOnClickListener { triggerBuy() }
        findViewById<Button>(R.id.btnCardRestore).setOnClickListener { triggerRestore() }

        billing = PlayBilling(this, object : PlayBilling.Listener {
            override fun onPrice(formattedPrice: String?) {
                playPrice = formattedPrice
                renderAccount()
            }

            override fun onPurchasePending() {
                Toast.makeText(this@MainActivity,
                    "Payment pending. ClipSync unlocks once Google confirms it.", Toast.LENGTH_LONG).show()
            }

            override fun onPurchaseVerified(paid: Boolean, message: String?) {
                if (paid) Toast.makeText(this@MainActivity, "ClipSync unlocked. Thanks!", Toast.LENGTH_LONG).show()
                else if (message != null) Toast.makeText(this@MainActivity, message, Toast.LENGTH_LONG).show()
                onPaidStateChanged()
            }
        }).also { it.start() }
    }

    private fun triggerSignIn(button: Button) {
        button.isEnabled = false
        Account.signIn(this) { error ->
            button.isEnabled = true
            if (error != null) Toast.makeText(this, error, Toast.LENGTH_LONG).show()
            billing?.restore(userInitiated = false)
            onPaidStateChanged()
        }
    }

    private fun triggerBuy() {
        billing?.launch()?.let { Toast.makeText(this, it, Toast.LENGTH_LONG).show() }
    }

    private fun triggerRestore() {
        Toast.makeText(this, "Checking your purchase…", Toast.LENGTH_SHORT).show()
        billing?.restore(userInitiated = true)
        Account.refresh(this, force = true) { paid ->
            if (!paid) Toast.makeText(this, "No purchase found on this account yet.", Toast.LENGTH_SHORT).show()
            onPaidStateChanged()
        }
    }

    private fun showAccountDialog() {
        accountDialog?.takeIf { it.isShowing }?.let {
            renderAccountDialog(it)
            return
        }
        billing?.reloadProductIfMissing()
        val view = layoutInflater.inflate(R.layout.dialog_account, null)
        val dialog = AlertDialog.Builder(this).setView(view).create()
        dialog.setOnDismissListener { if (accountDialog === dialog) accountDialog = null }
        accountDialog = dialog

        view.findViewById<Button>(R.id.btnSignIn).setOnClickListener { triggerSignIn(it as Button) }
        view.findViewById<Button>(R.id.btnBuy).setOnClickListener { triggerBuy() }
        view.findViewById<Button>(R.id.btnRestore).setOnClickListener { triggerRestore() }
        view.findViewById<Button>(R.id.btnSignOut).setOnClickListener {
            Account.signOut(this)
            onPaidStateChanged()
        }
        view.findViewById<Button>(R.id.btnPrivacy).setOnClickListener {
            dialog.dismiss()
            returningFromPrivacy = true
            startActivity(Intent(this, PrivacyActivity::class.java))
        }
        view.findViewById<Button>(R.id.btnDeleteAccount).setOnClickListener {
            AlertDialog.Builder(this).setTitle("Delete your ClipSync account?")
                .setMessage("This deletes your account and signs you out on every device. " +
                    "A Google Play purchase can be restored later on a new account; " +
                    "Google Play purchases are not refunded by deleting the account.")
                .setPositiveButton("Delete") { _, _ ->
                    Account.deleteAccount(this) { error ->
                        Toast.makeText(this, error ?: "Account deleted", Toast.LENGTH_LONG).show()
                        onPaidStateChanged()
                    }
                }
                .setNegativeButton("Cancel", null).show()
        }

        renderAccountDialog(dialog, view)
        dialog.show()
        dialog.window?.setBackgroundDrawableResource(R.drawable.bg_consent)
        val width = minOf(
            resources.displayMetrics.widthPixels - (32 * resources.displayMetrics.density).toInt(),
            (420 * resources.displayMetrics.density).toInt(),
        )
        dialog.window?.setLayout(width, android.view.ViewGroup.LayoutParams.WRAP_CONTENT)
    }

    /** Updates server controls when entitlement changes; custom-server sessions keep running. */
    private fun onPaidStateChanged() {
        refreshServerControls()
        renderAccount()
        if (ClipSyncSender.hasUsableSettings(this)) {
            if (PrivacyConsent.isGranted(this)) {
                startClipSyncServiceWithPermissionPrompt(ClipSyncService.ACTION_APP_OPENED)
            }
        } else {
            stopClipSyncService()
        }
        render()
    }

    private fun renderAccount() {
        val signedIn = Account.isSignedIn(this)
        val paid = Account.isPaid(this)
        val who = Account.email(this) ?: "Signed in"
        val buyLabel = playPrice?.let { getString(R.string.unlock_clipsync_price, it) }
            ?: getString(R.string.unlock_clipsync)

        ivAccountPlaceholder.visibility = if (signedIn) View.GONE else View.VISIBLE
        accountDot.visibility = if (signedIn) View.VISIBLE else View.GONE
        if (signedIn) {
            val dotColor = if (paid) R.color.cs_status_green else R.color.cs_accent_blue
            accountDot.backgroundTintList = ColorStateList.valueOf(getColor(dotColor))
        }

        val unlockCard = findViewById<View>(R.id.unlockCard)
        unlockCard.visibility = if (paid) View.GONE else View.VISIBLE
        if (!paid) {
            findViewById<TextView>(R.id.tvUnlockTitle).text = getString(
                if (signedIn) R.string.unlock_card_title_signed_in else R.string.unlock_card_title
            )
            findViewById<TextView>(R.id.tvUnlockSubtitle).text = if (signedIn) {
                getString(R.string.unlock_card_signed_in_hint, who)
            } else {
                getString(R.string.paywall_pitch_short)
            }
            findViewById<View>(R.id.btnCardSignIn).visibility = if (signedIn) View.GONE else View.VISIBLE
            val cardBuy = findViewById<Button>(R.id.btnCardBuy)
            cardBuy.text = buyLabel
            cardBuy.visibility = if (signedIn) View.VISIBLE else View.GONE
            findViewById<View>(R.id.btnCardRestore).visibility = if (signedIn) View.VISIBLE else View.GONE
        }

        accountDialog?.takeIf { it.isShowing }?.let { renderAccountDialog(it) }
    }

    private fun renderAccountDialog(dialog: AlertDialog, root: View? = dialog.window?.decorView) {
        val view = root ?: return
        val signedIn = Account.isSignedIn(this)
        val paid = Account.isPaid(this)
        val who = Account.email(this) ?: "Signed in"

        view.findViewById<View>(R.id.ivDialogPlaceholder)?.visibility = if (signedIn) View.GONE else View.VISIBLE
        val dot = view.findViewById<View>(R.id.dialogAccountDot)
        dot?.visibility = if (signedIn) View.VISIBLE else View.GONE
        if (signedIn) {
            dot?.backgroundTintList = ColorStateList.valueOf(
                getColor(if (paid) R.color.cs_status_green else R.color.cs_accent_blue)
            )
        }

        view.findViewById<TextView>(R.id.tvDialogAccountEmail)?.text =
            if (signedIn) who else getString(R.string.account_signed_out_title)
        val badge = view.findViewById<TextView>(R.id.tvDialogAccountBadge)
        badge?.text = when {
            !signedIn -> getString(R.string.account_signed_out_badge)
            paid -> getString(R.string.account_paid_badge)
            else -> getString(R.string.account_unpaid_badge)
        }
        badge?.setTextColor(getColor(if (paid) R.color.cs_status_green else R.color.cs_text_secondary))

        val pitch = view.findViewById<TextView>(R.id.tvDialogPaywallPitch)
        pitch?.text = getString(if (paid) R.string.paywall_pitch_paid else R.string.paywall_pitch_short)

        val buy = view.findViewById<Button>(R.id.btnBuy)
        buy?.text = playPrice?.let { getString(R.string.unlock_clipsync_price, it) } ?: getString(R.string.unlock_clipsync)
        view.findViewById<View>(R.id.btnSignIn)?.visibility = if (signedIn) View.GONE else View.VISIBLE
        buy?.visibility = if (signedIn && !paid) View.VISIBLE else View.GONE
        view.findViewById<View>(R.id.dialogSignedInActions)?.visibility = if (signedIn) View.VISIBLE else View.GONE
        view.findViewById<View>(R.id.btnRestore)?.visibility = if (signedIn && !paid) View.VISIBLE else View.GONE
        view.findViewById<View>(R.id.btnDeleteAccount)?.visibility = if (signedIn) View.VISIBLE else View.GONE
    }

    override fun onPause() {
        super.onPause()
        ClipState.setListener(null)
        stopPulse()
    }

    override fun onStop() {
        super.onStop()
        if (!PrivacyConsent.isGranted(this)) return
        val closeIntent = Intent(this, ClipSyncService::class.java).apply {
            action = ClipSyncService.ACTION_APP_CLOSED
        }
        startService(closeIntent)
    }

    private fun render() {
        val (title, color, animate) = when {
            !hasUsableSettings() ->
                Triple(getString(R.string.status_not_configured), R.color.cs_text_secondary, false)
            ClipState.connection == ClipState.Connection.CONNECTED ->
                Triple(getString(R.string.status_connected), R.color.cs_status_green, true)
            ClipState.connection == ClipState.Connection.CONNECTING ->
                Triple(getString(R.string.status_connecting), R.color.cs_status_orange, true)
            ClipState.connection == ClipState.Connection.DISCONNECTED ->
                Triple(getString(R.string.status_disconnected), R.color.cs_status_red, false)
            else -> Triple(getString(R.string.status_idle), R.color.cs_text_secondary, false)
        }
        tvStatusTitle.text = title
        tvStatus.text = when {
            !hasUsableSettings() -> if (Account.isPaid(this)) {
                "Enter your secret key below."
            } else {
                "Enter a custom server URL and secret key, or unlock ClipSync Lifetime."
            }
            ClipState.detail.isNotEmpty() -> ClipState.detail
            else -> "Syncs while the app is open" +
                if (switchService.isChecked) " and in the background." else "."
        }
        val tint = ColorStateList.valueOf(getColor(color))
        statusDot.backgroundTintList = tint
        statusHalo.backgroundTintList = tint
        if (animate) startPulse() else stopPulse()

        if (ClipState.lastText.isEmpty()) {
            lastReceivedGroup.visibility = View.GONE
        } else {
            lastReceivedGroup.visibility = View.VISIBLE
            tvLastReceivedFrom.text = getString(R.string.last_received_from, ClipState.lastDevice)
            tvLastReceived.text = ClipState.lastText
            val thumbnail = ClipState.lastImage
            ivLastImage.visibility = if (thumbnail != null) View.VISIBLE else View.GONE
            ivLastImage.setImageBitmap(thumbnail)
        }
    }

    /** Expanding halo behind the status dot; runs only while this screen is visible. */
    private fun startPulse() {
        if (pulse?.isRunning == true) return
        pulse = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = 1600
            repeatCount = ValueAnimator.INFINITE
            addUpdateListener {
                val fraction = it.animatedValue as Float
                statusHalo.scaleX = 1f + fraction
                statusHalo.scaleY = 1f + fraction
                statusHalo.alpha = 0.5f * (1f - fraction)
            }
            start()
        }
    }

    private fun stopPulse() {
        pulse?.cancel()
        pulse = null
        statusHalo.alpha = 0f
    }

    private fun sendClipboardNow() {
        if (!PrivacyConsent.isGranted(this)) {
            withClipboardConsent { sendClipboardNow() }
            return
        }
        if (!hasUsableSettings() || !ClipSyncSender.hasUsableSettings(this)) {
            Toast.makeText(this, "Save Server URL and Secret Key first!", Toast.LENGTH_SHORT).show()
            return
        }
        val clipboard = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        val clip = clipboard.primaryClip
        val image = ClipImages.imageOf(this, clip)
        if (image != null) {
            if (ClipImages.isOwn(this, image.first)) {
                Toast.makeText(this, "Image already synced by ClipSync", Toast.LENGTH_SHORT).show()
                return
            }
            val blocked = ClipSyncSender.imageBlockReason(this)
            if (blocked != null) {
                Toast.makeText(this, blocked, Toast.LENGTH_LONG).show()
                return
            }
            ClipSyncSender.dispatchImage(this, image.first, source = "in_app_button", force = true)
            Toast.makeText(this, "Sending clipboard", Toast.LENGTH_SHORT).show()
            return
        }
        val text = if (clip != null && clip.itemCount > 0) {
            (0 until clip.itemCount)
                .firstNotNullOfOrNull { idx -> clip.getItemAt(idx).coerceToText(this)?.toString()?.takeIf { it.isNotBlank() } }
        } else {
            null
        }
        if (text.isNullOrBlank()) {
            Toast.makeText(this, "Clipboard is empty", Toast.LENGTH_SHORT).show()
            return
        }
        ClipSyncSender.dispatchText(this, text, source = "in_app_button", force = true)
        Toast.makeText(this, "Sending clipboard", Toast.LENGTH_SHORT).show()
    }

    private fun pickAndSendImage() {
        if (!PrivacyConsent.isGranted(this)) {
            withClipboardConsent { pickAndSendImage() }
            return
        }
        if (!hasUsableSettings() || !ClipSyncSender.hasUsableSettings(this)) {
            Toast.makeText(this, "Save Server URL and Secret Key first!", Toast.LENGTH_SHORT).show()
            return
        }
        val blocked = ClipSyncSender.imageBlockReason(this)
        if (blocked != null) {
            Toast.makeText(this, blocked, Toast.LENGTH_LONG).show()
            return
        }
        val fallbackIntent = Intent(Intent.ACTION_GET_CONTENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "image/*"
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            try {
                val pickIntent = Intent(MediaStore.ACTION_PICK_IMAGES).apply { type = "image/*" }
                @Suppress("DEPRECATION")
                startActivityForResult(pickIntent, REQUEST_PICK_IMAGE)
                return
            } catch (_: ActivityNotFoundException) {
            }
        }
        @Suppress("DEPRECATION")
        startActivityForResult(fallbackIntent, REQUEST_PICK_IMAGE)
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != REQUEST_PICK_IMAGE || resultCode != RESULT_OK) return
        val uri = data?.data
            ?: data?.clipData?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.uri
            ?: return
        if (!PrivacyConsent.isGranted(this) || !ClipSyncSender.hasUsableSettings(this)) return
        ClipSyncSender.stageAndDispatchImage(
            activity = this,
            uri = uri,
            source = "photo_picker",
            failMessage = "Could not read selected image"
        )
    }

    private fun copyLastReceived() {
        val imageUri = ClipState.lastImageUri
        if (imageUri != null) {
            ClipImages.setClipboard(this, imageUri)
            Toast.makeText(this, "Image copied to clipboard", Toast.LENGTH_SHORT).show()
            return
        }
        val text = ClipState.lastText
        if (text.isEmpty()) return
        (getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager)
            .setPrimaryClip(ClipData.newPlainText("ClipSync", text))
        Toast.makeText(this, "Copied to clipboard", Toast.LENGTH_SHORT).show()
    }

    private fun startClipSyncServiceWithPermissionPrompt(action: String? = null) {
        val prefs = getSharedPreferences("clipsync_prefs", MODE_PRIVATE)
        if (RelayAddress.effective(prefs, Account.isPaid(this)).isEmpty()) return
        if (!PrivacyConsent.isGranted(this)) {
            withClipboardConsent { startClipSyncServiceWithPermissionPrompt(action) }
            return
        }
        if (needsPersistentNotification() && requestNotificationPermissionIfNeeded()) {
            startServiceAfterNotificationPrompt = true
            pendingServiceAction = action
            return
        }
        startClipSyncService(action)
    }

    private fun requestNotificationPermissionIfNeeded(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return false
        if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) {
            return false
        }

        requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQUEST_POST_NOTIFICATIONS)
        return true
    }

    private fun startClipSyncService(action: String? = null) {
        val prefs = getSharedPreferences("clipsync_prefs", MODE_PRIVATE)
        if (!PrivacyConsent.isGranted(this) || RelayAddress.effective(prefs, Account.isPaid(this)).isEmpty()) return
        val intent = Intent(this, ClipSyncService::class.java).apply {
            if (action != null) this.action = action
        }
        if (needsPersistentNotification() && Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(intent)
        } else {
            startService(intent)
        }
    }

    private fun stopClipSyncService() {
        stopService(Intent(this, ClipSyncService::class.java))
    }

    private fun withClipboardConsent(onAllowed: () -> Unit) {
        if (PrivacyConsent.isGranted(this)) {
            onAllowed()
            return
        }
        if (consentDialog?.isShowing == true) return
        val content = layoutInflater.inflate(R.layout.dialog_clipboard_consent, null)
        val dialog = AlertDialog.Builder(this).setView(content)
            .setOnCancelListener { declineClipboardConsent() }.create()
        consentDialog = dialog
        content.findViewById<Button>(R.id.btnAllowSync).setOnClickListener {
            PrivacyConsent.grant(this)
            dialog.dismiss()
            onAllowed()
        }
        content.findViewById<Button>(R.id.btnDeclineSync).setOnClickListener {
            dialog.dismiss()
            declineClipboardConsent()
        }
        content.findViewById<Button>(R.id.btnConsentPrivacy).setOnClickListener {
            dialog.dismiss()
            returningFromPrivacy = true
            startActivity(Intent(this, PrivacyActivity::class.java))
        }
        dialog.show()
        dialog.window?.setBackgroundDrawableResource(R.drawable.bg_consent)
        val width = minOf(resources.displayMetrics.widthPixels - (32 * resources.displayMetrics.density).toInt(),
            (420 * resources.displayMetrics.density).toInt())
        dialog.window?.setLayout(width, android.view.ViewGroup.LayoutParams.WRAP_CONTENT)
        // Keep actions visible with large fonts, small screens and landscape.
        val body = content.findViewById<android.widget.ScrollView>(R.id.consentBody)
        content.measure(View.MeasureSpec.makeMeasureSpec(width, View.MeasureSpec.EXACTLY),
            View.MeasureSpec.makeMeasureSpec(0, View.MeasureSpec.UNSPECIFIED))
        val fixedHeight = content.measuredHeight - body.measuredHeight
        val available = (resources.displayMetrics.heightPixels * 0.8f).toInt() - fixedHeight
        body.layoutParams = body.layoutParams.apply { height = minOf(body.measuredHeight, available.coerceAtLeast(64)) }
    }

    private fun declineClipboardConsent() {
        PrivacyConsent.revoke(this)
        stopClipSyncService()
        refreshingPrivacyControls = true
        switchService.isChecked = false
        switchSendNotificationAction.isChecked = false
        refreshingPrivacyControls = false
    }

    private fun hasUsableSettings(): Boolean {
        val paid = Account.isPaid(this)
        val useCustomServer = !paid || switchCustomServer.isChecked
        val urlText = editServerUrl.text.toString().trim()
        return (!useCustomServer || (urlText.isNotEmpty() && (paid || !RelayAddress.isOfficial(urlText)))) &&
            editSecretKey.text.toString().trim().isNotEmpty()
    }

    private fun refreshServerControls() {
        val prefs = getSharedPreferences("clipsync_prefs", MODE_PRIVATE)
        val paid = Account.isPaid(this)
        val savedUrl = prefs.getString("server_url", "")?.trim().orEmpty()
        val normalizedUrl = if (savedUrl.isEmpty()) "" else runCatching { RelayAddress.normalize(savedUrl) }.getOrDefault(savedUrl)
        if (normalizedUrl.isNotEmpty() && normalizedUrl != savedUrl && !RelayAddress.isOfficial(normalizedUrl)) {
            prefs.edit().putString("server_url", normalizedUrl).apply()
        }
        editServerUrl.setText(if (RelayAddress.isOfficial(normalizedUrl)) "" else normalizedUrl)
        refreshingPrivacyControls = true
        switchCustomServer.isChecked = if (!paid) true else prefs.getBoolean(RelayAddress.PREF_CUSTOM_SERVER, false)
        switchCustomServer.isEnabled = paid
        refreshingPrivacyControls = false
        updateServerVisibility()
    }

    private fun updateServerVisibility() {
        val visible = !Account.isPaid(this) || switchCustomServer.isChecked
        val visibility = if (visible) View.VISIBLE else View.GONE
        editServerUrl.visibility = visibility
        findViewById<View>(R.id.labelServerUrl).visibility = visibility
    }

    private fun openExternalUrl(url: String) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, android.net.Uri.parse(url)))
        } catch (_: ActivityNotFoundException) {
            Toast.makeText(this, "No browser app found to open $url", Toast.LENGTH_SHORT).show()
        }
    }

    private fun needsPersistentNotification(): Boolean = ClipSyncSender.needsPersistentNotification(this)

    @Deprecated("Deprecated in Java")
    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQUEST_POST_NOTIFICATIONS) return

        if (grantResults.firstOrNull() != PackageManager.PERMISSION_GRANTED) {
            Toast.makeText(
                this,
                "ClipSync can still sync, but Android may hide its notification.",
                Toast.LENGTH_LONG
            ).show()
        }

        if (startServiceAfterNotificationPrompt) {
            startServiceAfterNotificationPrompt = false
            startClipSyncService(pendingServiceAction)
            pendingServiceAction = null
        }
    }
}
