package de.makerslice.app.ui

import android.graphics.BitmapFactory
import androidx.annotation.OptIn
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.MediaItem
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import android.view.TextureView
import de.makerslice.app.printer.AnycubicLanClient
import de.makerslice.app.printer.Http
import de.makerslice.app.printer.MoonrakerClient
import de.makerslice.app.printer.PrinterConnection
import de.makerslice.app.printer.PrinterDriver
import de.makerslice.app.printer.PrinterStatus
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext
import okhttp3.Request

/** Live picture of the print bed: snapshots on Moonraker printers, the FLV video stream on the Kobra S1. */
@Composable
fun CameraPanel(p: PrinterConnection, driver: PrinterDriver, s: PrinterStatus) {
    var show by remember(p.id) { mutableStateOf(s.isActive) }
    Panel("Kamera") {
        when {
            driver is AnycubicLanClient || driver is MoonrakerClient -> {
                if (show) {
                    Box(Modifier.fillMaxWidth().aspectRatio(16f / 9f).clip(RoundedCornerShape(10.dp)).background(Color.Black).testTag("camera"),
                        contentAlignment = Alignment.Center) {
                        when (driver) {
                            is MoonrakerClient -> SnapshotCamera(driver)
                            is AnycubicLanClient -> KobraCamera(p, driver, s)
                            else -> {}
                        }
                    }
                }
                TextButton(onClick = { show = !show }) { Text(if (show) "Kamera ausblenden" else "Kamera anzeigen") }
            }
            else -> Text("Die Kamera des ${p.printerModel.shortName} zeigt die App noch nicht – im Bambu-Handy-App oder am Drucker-Display ansehen.",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

/** About one picture per second; the U1's camera service is woken every few seconds. */
@Composable
private fun SnapshotCamera(driver: MoonrakerClient) {
    var image by remember { mutableStateOf<ImageBitmap?>(null) }
    var failed by remember { mutableStateOf(false) }
    LaunchedEffect(driver) {
        var lastWake = 0L
        while (isActive) {
            val now = System.currentTimeMillis()
            if (now - lastWake > 5_000) { runCatching { driver.wakeCamera() }; lastWake = now }
            val bitmap = withContext(Dispatchers.IO) {
                runCatching {
                    val url = driver.cameraSnapshotUrl() ?: return@runCatching null
                    val (code, bytes) = Http.execute(Request.Builder().url("$url?t=$now").build())
                    if (code == 200) BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap() else null
                }.getOrNull()
            }
            if (bitmap != null) { image = bitmap; failed = false } else if (image == null) failed = true
            delay(1_000)
        }
    }
    image?.let { Image(it, "Kamera", Modifier.fillMaxSize(), contentScale = ContentScale.Fit) }
        ?: if (failed) Text("Kein Kamerabild", color = Color.White) else CircularProgressIndicator(color = Color.White)
}

@OptIn(UnstableApi::class)
@Composable
private fun KobraCamera(p: PrinterConnection, driver: AnycubicLanClient, s: PrinterStatus) {
    val context = LocalContext.current
    // The printer reports its own address in the stream URL; use the address the app reached it under.
    val url = s.cameraStreamUrl?.let { raw ->
        runCatching {
            val u = java.net.URI(raw)
            java.net.URI(u.scheme, u.userInfo, p.hostOnly, u.port, u.path, u.query, u.fragment).toString()
        }.getOrNull()
    }
    var started by remember { mutableStateOf(false) }
    LaunchedEffect(driver) { started = runCatching { driver.startCamera() }.isSuccess }
    if (url == null || !started) {
        CircularProgressIndicator(color = Color.White)
        return
    }
    val player = remember(url) {
        ExoPlayer.Builder(context).build().apply {
            addListener(object : androidx.media3.common.Player.Listener {
                override fun onPlayerError(error: androidx.media3.common.PlaybackException) { android.util.Log.w("MakerSlice", "Kamera", error) }
            })
            setMediaItem(MediaItem.fromUri(url))
            playWhenReady = true
            prepare()
        }
    }
    DisposableEffect(player) {
        onDispose {
            player.release()
            // Switch the printer's camera off again (it keeps streaming otherwise).
            CoroutineScope(Dispatchers.IO).launch { runCatching { driver.stopCamera() } }
        }
    }
    // A TextureView (not PlayerView's SurfaceView): it scrolls with the list and shows up in screenshots.
    AndroidView({ TextureView(it).also(player::setVideoTextureView) }, Modifier.fillMaxSize())
}
