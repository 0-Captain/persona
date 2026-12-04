package persona.core.contracts

import org.junit.Assert.*
import org.junit.Test

/** The node's machine problems in the latest metric sample (#20496, docs/protocol/protocol.md MetricSample). */
class MachineProblemContractTest {
    private fun sample(problems: String?): MetricSample {
        val tail = problems?.let { ""","problems":$it""" } ?: ""
        return JsonCodec.decodeFromString<MetricSample>("""{"t":1790003600,"cpu":42.5,"mem_used":50,"mem_total":100$tail}""")
    }

    @Test fun decodesTheNodesProblems() {
        val problems = sample("""[
          {"kind":"disk","severity":"critical","used":107000000000,"limit":107374182400,"mount":"/","holds":["persona","home","system"]},
          {"kind":"processes","severity":"warning","used":2410,"limit":2666,"culprit":"Helper","culprit_count":312},
          {"kind":"open_files","severity":"warning","used":9310,"limit":10240}
        ]""").problems!!
        assertEquals(listOf("disk", "processes", "open_files"), problems.map { it.kind })
        assertEquals("/", problems[0].mount)
        assertEquals(listOf("persona", "home", "system"), problems[0].holds)
        assertEquals(374_182_400L, problems[0].free)
        assertEquals("Helper", problems[1].culprit)
        assertEquals(312, problems[1].culpritCount)
        assertEquals(9310f / 10240f, problems[2].share, 0.0001f)
    }

    /** Older nodes and hubs send none; nothing new in a problem breaks the sample around it. */
    @Test fun olderHubsAndUnknownValuesStillDecode() {
        assertNull(sample(null).problems)
        assertNull(sample("null").problems)
        assertEquals(emptyList<MachineProblem>(), sample("[]").problems)
        val problems = sample("""[
          {"kind":"inodes","severity":"warning","used":1,"limit":2,"extra":{"a":1}},
          {"kind":"processes","severity":"dire","used":"many","limit":2666,"culprit":7,"culprit_count":"lots"}
        ]""").problems!!
        assertEquals("inodes", problems[0].kind)
        assertEquals("dire", problems[1].severity)
        assertEquals(0L, problems[1].used)
        assertEquals(2666L, problems[1].limit)
        assertNull(problems[1].culprit)
        assertNull(problems[1].culpritCount)
        // Not a problem at all: the list goes, the sample stays.
        val odd = sample("""["not a problem"]""")
        assertNull(odd.problems)
        assertEquals(42.5, odd.cpu!!, 0.0)
        assertEquals(50L, odd.memUsed)
    }

    @Test fun shareAndFreeStayInRange() {
        assertEquals(0f, MachineProblem(kind = "processes", used = 5, limit = 0).share)
        assertEquals(1f, MachineProblem(kind = "processes", used = 3000, limit = 2666).share)
        assertEquals(0L, MachineProblem(kind = "disk", used = 120, limit = 100).free)
    }
}
