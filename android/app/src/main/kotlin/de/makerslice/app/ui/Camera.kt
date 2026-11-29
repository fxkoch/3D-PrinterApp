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
import de.makerslice.app.printer.BambuLanClient
import de.makerslice.app.printer.BambuCamera
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.LifecycleStartEffect
import androidx.lifecycle.Lifecycle
import androidx.compose.foundation.layout.padding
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

/** Live picture of the print bed: snapshots (U1), the FLV video (Kobra S1), the chamber camera (Bambu, direct way only). */
@Composable
fun CameraPanel(p: PrinterConnection, driver: PrinterDriver, s: PrinterStatus) {
    var show by remember(p.id) { mutableStateOf(s.isActive) }
    val bambuCamera = (driver as? BambuLanClient)?.camera
    Panel("Kamera") {
        val available = driver is MoonrakerClient || driver is AnycubicLanClient || bambuCamera != null
        if (!available) {
            Text(if (driver is BambuLanClient && driver.cloud != null) "Über die Bambu Cloud gibt Bambu anderen Apps kein Kamerabild. Im Heimnetz – oder unterwegs per Tailscale – zeigt die App die Kamera; sonst in Bambu Handy ansehen."
                else "Für die Kamera den Zugangscode eintragen.",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            return@Panel
        }
        if (show) {
            Box(Modifier.fillMaxWidth().aspectRatio(16f / 9f).clip(RoundedCornerShape(10.dp)).background(Color.Black).testTag("camera"),
                contentAlignment = Alignment.Center) {
                when {
                    driver is MoonrakerClient -> SnapshotCamera(driver)
                    driver is AnycubicLanClient -> KobraCamera(p, driver, s)
                    bambuCamera != null -> BambuCameraView(bambuCamera)
                }
            }
        }
        TextButton(onClick = { show = !show }) { Text(if (show) "Kamera ausblenden" else "Kamera anzeigen") }
    }
}

/** Runs [block] only while the app is in front (no streaming in the background). */
@Composable
private fun WhileStarted(key: Any, block: suspend kotlinx.coroutines.CoroutineScope.() -> Unit) {
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(key, lifecycle) { lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) { block() } }
}

/** About one picture per second; the U1's camera service is woken every few seconds. */
@Composable
private fun SnapshotCamera(driver: MoonrakerClient) {
    var image by remember { mutableStateOf<ImageBitmap?>(null) }
    var failed by remember { mutableStateOf(false) }
    WhileStarted(driver) {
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
    image?.let { Image(it, "Kamerabild", Modifier.fillMaxSize(), contentScale = ContentScale.Fit) }
        ?: if (failed) Text("Kein Kamerabild", color = Color.White) else CircularProgressIndicator(color = Color.White)
}

/** Bambu P1S/A1 chamber camera (JPEG pictures, port 6000); reconnects after a break. */
@Composable
private fun BambuCameraView(camera: BambuCamera) {
    var image by remember { mutableStateOf<ImageBitmap?>(null) }
    var problem by remember { mutableStateOf<String?>(null) }
    WhileStarted(camera) {
        while (isActive) {
            try {
                camera.frames().collect { jpeg ->
                    BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size)?.asImageBitmap()?.let { image = it; problem = null }
                }
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                if (image == null) problem = e.message ?: "Kein Kamerabild"
                delay(3_000)
            }
        }
    }
    image?.let { Image(it, "Kamerabild", Modifier.fillMaxSize(), contentScale = ContentScale.Fit) }
        ?: problem?.let { Text(it, color = Color.White, modifier = Modifier.padding(12.dp)) }
        ?: CircularProgressIndicator(color = Color.White)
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
    // In the background the video pauses (and starts again in front).
    LifecycleStartEffect(player) {
        player.play()
        onStopOrDispose { player.pause() }
    }
    DisposableEffect(player) {
        onDispose {
            player.release()
            // Switch the printer's camera off again – only over a connection that is still open.
            driver.stopCameraIfConnected()
        }
    }
    // A TextureView (not PlayerView's SurfaceView): it scrolls with the list and shows up in screenshots.
    AndroidView({ TextureView(it).also(player::setVideoTextureView) }, Modifier.fillMaxSize())
}
