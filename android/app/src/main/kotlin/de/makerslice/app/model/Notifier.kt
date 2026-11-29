package de.makerslice.app.model

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import de.makerslice.app.MainActivity
import de.makerslice.app.R
import de.makerslice.app.printer.PrinterConnection
import de.makerslice.app.printer.PrinterStatus
import java.util.concurrent.TimeUnit

/** Notifications when a print is done, stopped or paused – also while the app is closed (checked every 15 minutes). */
object Notifier {
    private const val CHANNEL = "print-status"

    fun setup(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java)
        manager?.createNotificationChannel(NotificationChannel(CHANNEL, "Druckstatus", NotificationManager.IMPORTANCE_DEFAULT).apply {
            description = "Druck fertig, abgebrochen, pausiert oder mit Fehler"
        })
        val request = PeriodicWorkRequestBuilder<StatusWorker>(15, TimeUnit.MINUTES)
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .build()
        WorkManager.getInstance(context).enqueueUniquePeriodicWork("printer-status", ExistingPeriodicWorkPolicy.KEEP, request)
    }

    /** The message for a change of the job state, or null when it is not worth a notification. */
    fun message(old: PrinterStatus.JobState?, new: PrinterStatus, fileName: String?): Pair<String, String>? {
        if (old == null || old == new.state) return null
        val file = fileName?.substringAfterLast('/')?.let { " „$it“" } ?: ""
        return when (new.state) {
            PrinterStatus.JobState.Complete -> "Druck fertig" to "Der Druck$file ist fertig."
            PrinterStatus.JobState.Error -> "Druck gestoppt" to (new.stateMessage ?: "Der Drucker meldet einen Fehler.")
            PrinterStatus.JobState.Paused -> "Druck pausiert" to (new.stateMessage ?: "Der Druck$file wurde angehalten.")
            PrinterStatus.JobState.Cancelled -> if (old == PrinterStatus.JobState.Printing || old == PrinterStatus.JobState.Paused) "Druck abgebrochen" to "Der Druck$file wurde abgebrochen." else null
            else -> null
        }
    }

    fun post(context: Context, p: PrinterConnection, title: String, text: String) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        val open = PendingIntent.getActivity(context, p.id.hashCode(),
            // SINGLE_TOP: an open app gets the printer via onNewIntent instead of a second screen.
            Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                .putExtra(MainActivity.EXTRA_PRINTER, p.id),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val n = NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle("${p.name}: $title")
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
        runCatching { NotificationManagerCompat.from(context).notify(p.id.hashCode(), n) }
    }
}

/** Asks every printer for its state in the background (home network, address on the way or Bambu Cloud). */
class StatusWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val manager = PrinterManager.get(applicationContext)
        if (manager.inForeground) return Result.success()   // the app polls itself
        manager.refreshAll()
        if (!manager.inForeground) manager.disconnectAll()
        return Result.success()
    }
}
