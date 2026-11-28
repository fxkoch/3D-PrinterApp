package de.makerslice.app.model

import de.makerslice.app.printer.PrinterStatus
import de.makerslice.app.printer.PrinterStatus.JobState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class NotifierTest {
    private fun s(state: JobState, message: String? = null) = PrinterStatus(state = state, stateMessage = message)

    @Test fun onlyRealChangesAreReported() {
        assertEquals("Druck fertig", Notifier.message(JobState.Printing, s(JobState.Complete), "gcodes/Würfel.gcode")?.first)
        assertEquals("Der Druck „Würfel.gcode“ ist fertig.", Notifier.message(JobState.Printing, s(JobState.Complete), "gcodes/Würfel.gcode")?.second)
        assertEquals("AMS-Meldung", Notifier.message(JobState.Printing, s(JobState.Error, "AMS-Meldung"), null)?.second)
        assertEquals("Druck pausiert", Notifier.message(JobState.Printing, s(JobState.Paused), null)?.first)
        assertNull("first look after installing: no notification", Notifier.message(null, s(JobState.Complete), null))
        assertNull("no change", Notifier.message(JobState.Complete, s(JobState.Complete), null))
        assertNull("a print starting is not news", Notifier.message(JobState.Standby, s(JobState.Printing), null))
        assertNull("idle printer that still reports the last cancel", Notifier.message(JobState.Standby, s(JobState.Cancelled), null))
    }
}
