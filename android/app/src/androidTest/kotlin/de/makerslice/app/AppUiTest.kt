package de.makerslice.app

import android.graphics.Bitmap
import androidx.compose.ui.graphics.asAndroidBitmap
import androidx.compose.ui.test.ExperimentalTestApi
import androidx.compose.ui.test.SemanticsNodeInteractionsProvider
import androidx.compose.ui.test.captureToImage
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.hasScrollAction
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.rule.GrantPermissionRule
import de.makerslice.app.model.PrinterManager
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

/**
 * The app in the emulator against the virtual printers on the Mac (10.0.2.2 from inside the emulator):
 * u1_multiace_sim.py (:17125) and kobra_s1_sim.py --host 10.0.2.2. Never against real printers.
 */
@OptIn(ExperimentalTestApi::class)
@RunWith(AndroidJUnit4::class)
class AppUiTest {
    @get:Rule val compose = createEmptyComposeRule()
    /** Notifications allowed up front: the app asks once a printer exists, and the system dialog would cover it. */
    @get:Rule val notifications: GrantPermissionRule = GrantPermissionRule.grant(android.Manifest.permission.POST_NOTIFICATIONS)
    private var scenario: ActivityScenario<MainActivity>? = null
    private val context get() = InstrumentationRegistry.getInstrumentation().targetContext

    @Before fun start() {
        PrinterManager.resetForTests(context)
        scenario = ActivityScenario.launch(MainActivity::class.java)
    }

    @After fun stop() {
        scenario?.close()
        de.makerslice.app.printer.BambuCloud.testEndpoint = null
    }

    /** The real screen (also video surfaces, which a Compose capture leaves black). */
    private fun shot(name: String) {
        compose.waitForIdle()
        val bitmap = InstrumentationRegistry.getInstrumentation().uiAutomation.takeScreenshot() ?: compose.onRoot().captureToImage().asAndroidBitmap()
        val dir = File(context.filesDir, "screenshots").apply { mkdirs() }
        File(dir, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    /** Lets the app run for a while (Thread.sleep would stop the Compose test clock). */
    private fun idle(ms: Long) {
        val end = System.currentTimeMillis() + ms
        compose.waitUntil(ms + 5_000) { System.currentTimeMillis() >= end }
    }

    private fun SemanticsNodeInteractionsProvider.waitForText(text: String, timeout: Long = 25_000) =
        compose.waitUntil(timeout) { compose.onAllNodesWithText(text, substring = true).fetchSemanticsNodes().isNotEmpty() }

    private fun addPrinter(modelTag: String, host: String) {
        compose.onNodeWithTag("addPrinter").performClick()
        compose.onNodeWithTag("model-$modelTag").performClick()
        compose.onNodeWithTag("printerHost").performTextInput(host)
        compose.onNodeWithTag("savePrinter").performClick()
    }

    @Test fun emptyStartAndAddingTheVirtualU1() {
        compose.waitForText("Kein Drucker")
        shot("01-leer")
        addPrinter("snapmakerU1", "10.0.2.2:17125")
        compose.waitForText("Bereit")
        shot("02-liste-u1")
        compose.onNodeWithText("Snapmaker U1", substring = true).performClick()
        compose.waitForText("Temperaturen")
        compose.waitForText("Düse 4")
        shot("03-u1-details")
        // Turning the phone recreates the screen: the printer stays connected.
        scenario!!.recreate()
        compose.waitForText("Düse 4")
        compose.onNode(hasScrollAction()).performScrollToNode(hasText("Druckdateien"))
        compose.waitForText("Datei vom Handy senden")
        shot("04-u1-dateien")
    }

    @Test fun theNetworkSearchFindsTheVirtualKobraAndItsCamera() {
        compose.onNodeWithTag("addPrinter").performClick()
        // The emulator's network is 10.0.2.0/24; the Mac (10.0.2.2) answers like a Kobra S1 in LAN mode.
        compose.waitUntil(60_000) { compose.onAllNodes(hasTestTag("found-10.0.2.2")).fetchSemanticsNodes().isNotEmpty() }
        shot("05-suche")
        compose.onNodeWithTag("found-10.0.2.2").performClick()
        compose.onNodeWithTag("savePrinter").performClick()
        compose.waitForText("Bereit")
        compose.onNodeWithText("Anycubic Kobra S1", substring = true).performClick()
        compose.waitForText("ACE Pro", 30_000)
        compose.onNodeWithText("Kamera anzeigen").performClick()
        idle(8_000)
        shot("06-kobra-details")
    }

    /** bambu_p1s_sim.py --model a1 --cloud --bind 0.0.0.0 (ports 28883/28884) plays the Bambu Cloud. */
    @Test fun theBambuAccountAddsThePrinterAndShowsItsStatusOverTheCloud() {
        de.makerslice.app.printer.BambuCloud.testEndpoint = de.makerslice.app.printer.BambuCloud.TestEndpoint("http://10.0.2.2:28884", "10.0.2.2", 28883)
        compose.onNodeWithTag("tab-settings").performClick()
        compose.onNodeWithTag("bambuAccount").performClick()
        compose.onNodeWithTag("bambuEmail").performTextInput("test@makerslice.invalid")
        compose.onNodeWithTag("bambuPassword").performTextInput("geheim")
        compose.onNodeWithTag("bambuLogin").performClick()
        compose.waitForText("A1 bei Freunden")
        shot("08-bambu-konto")
        compose.onNodeWithTag("addCloud-03900A000000001").performClick()
        compose.waitForText("in der App")
        compose.onNodeWithText("Zu den Druckern").performClick()
        compose.waitForText("über Bambu Cloud", 40_000)
        shot("09-liste-cloud")
        compose.onNodeWithText("A1 bei Freunden").performClick()
        compose.waitForText("Über die Bambu Cloud")
        compose.waitForText("AMS lite")
        shot("10-a1-cloud")
    }

    @Test fun anA1SerialSwitchesTheModel() {
        compose.onNodeWithTag("addPrinter").performClick()
        compose.onNodeWithTag("model-bambuP1S").performClick()
        compose.onNodeWithTag("printerSerial").performTextInput("03900A000000001")
        compose.waitForText("Laut Seriennummer ein Bambu Lab A1")
        compose.onNodeWithTag("printerHost").performTextInput("10.0.2.2")
        shot("07-a1-formular")
        compose.onNodeWithTag("savePrinter").performClick()
        compose.waitForText("Bambu Lab A1")
    }
}
