package de.makerslice.app.model

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import de.makerslice.app.printer.BambuCloud
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONObject
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * The Bambu account of this phone. Only the login token is kept (never the password), encrypted with a key from the
 * Android Keystore that cannot leave the device.
 */
class BambuAccountStore(context: Context) {
    private val prefs = context.getSharedPreferences("bambu", Context.MODE_PRIVATE)
    private val _account = MutableStateFlow(load())
    val account: StateFlow<BambuCloud.Account?> = _account.asStateFlow()

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getEntry(ALIAS, null) as? KeyStore.SecretKeyEntry)?.let { return it.secretKey }
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        gen.init(KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
        return gen.generateKey()
    }

    private fun load(): BambuCloud.Account? = runCatching {
        val data = prefs.getString("account", null) ?: return null
        val raw = Base64.decode(data, Base64.NO_WRAP)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, raw.copyOfRange(0, 12)))
        BambuCloud.Account.fromJson(JSONObject(String(cipher.doFinal(raw.copyOfRange(12, raw.size)))))
    }.getOrNull()

    fun save(account: BambuCloud.Account) {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val sealed = cipher.iv + cipher.doFinal(account.toJson().toString().toByteArray())
        prefs.edit().putString("account", Base64.encodeToString(sealed, Base64.NO_WRAP)).apply()
        _account.value = account
    }

    /** Bambu refused the token before its time (password changed, session ended): ask for a new login. */
    fun markExpired() {
        _account.value?.takeIf { !it.expired }?.let { save(it.copy(expiresAt = 0)) }
    }

    fun logout() {
        prefs.edit().remove("account").apply()
        _account.value = null
    }

    private companion object {
        const val ALIAS = "makerslice-bambu-account"
    }
}
