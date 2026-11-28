package de.makerslice.app.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import de.makerslice.app.printer.PrinterStatus

private val Blue = Color(0xFF1F6FEB)

private val Light = lightColorScheme(
    primary = Blue, onPrimary = Color.White, primaryContainer = Color(0xFFDCE8FF), onPrimaryContainer = Color(0xFF0B2A5B),
    secondaryContainer = Color(0xFFDCE8FF), onSecondaryContainer = Color(0xFF0B2A5B),
    background = Color(0xFFF2F3F6), surface = Color(0xFFF2F3F6), surfaceVariant = Color(0xFFE6E8EC),
    surfaceContainerLowest = Color.White, surfaceContainerLow = Color.White, surfaceContainer = Color.White,
    surfaceContainerHigh = Color.White, surfaceContainerHighest = Color.White,
)
private val Dark = darkColorScheme(
    primary = Color(0xFF7AAEFF), onPrimary = Color(0xFF00285E), primaryContainer = Color(0xFF173A6E), onPrimaryContainer = Color(0xFFDCE8FF),
    secondaryContainer = Color(0xFF173A6E), onSecondaryContainer = Color(0xFFDCE8FF),
    background = Color(0xFF111316), surface = Color(0xFF111316), surfaceVariant = Color(0xFF24272C),
    surfaceContainerLowest = Color(0xFF1C1E22), surfaceContainerLow = Color(0xFF1C1E22), surfaceContainer = Color(0xFF1C1E22),
    surfaceContainerHigh = Color(0xFF1C1E22), surfaceContainerHighest = Color(0xFF1C1E22),
)

@Composable
fun MakerSliceTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = if (isSystemInDarkTheme()) Dark else Light, content = content)
}

/** Colour of a job state (the same meaning as on the iPhone). */
val PrinterStatus.JobState.color: Color
    get() = when (this) {
        PrinterStatus.JobState.Printing -> Color(0xFF1F6FEB)
        PrinterStatus.JobState.Paused -> Color(0xFFE8A317)
        PrinterStatus.JobState.Complete -> Color(0xFF2EA043)
        PrinterStatus.JobState.Error -> Color(0xFFD1242F)
        PrinterStatus.JobState.Cancelled -> Color(0xFF8B949E)
        else -> Color(0xFF8B949E)
    }
