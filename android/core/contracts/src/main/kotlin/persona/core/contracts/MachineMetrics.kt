@file:OptIn(kotlinx.serialization.ExperimentalSerializationApi::class)

package persona.core.contracts

import kotlinx.serialization.KeepGeneratedSerializer
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/**
 * What keeps a computer from running Agents now (#20496, docs/server/machines.md "Health problems"), in its latest sample:
 * a disk nearly full ([used] and [limit] in bytes, like df), the user's processes or the node's open files near their
 * limit (counts). A critical one refuses Agent starts there. Older nodes and hubs send none. A field of the wrong type
 * reads as its default, so a problem never breaks the sample; the app skips a kind or severity it does not know.
 */
@KeepGeneratedSerializer
@Serializable(with = MachineProblemSerializer::class)
data class MachineProblem(
    /** `disk`, `processes` or `open_files`; newer nodes may name others. */
    val kind: String = "",
    /** `warning` or `critical`. */
    val severity: String = "",
    val used: Long = 0L,
    val limit: Long = 0L,
    /** A disk's mount point. */
    val mount: String? = null,
    /** What of the computer's a disk holds, most important first: persona, workspace, home, temp, system. */
    val holds: List<String>? = null,
    /** processes: the program holding the most ended processes it never reaped, and how many (50 or more). */
    val culprit: String? = null,
    @SerialName("culprit_count") val culpritCount: Int? = null,
) {
    /** A disk's free bytes (its size less what is used, as df counts them). */
    val free: Long get() = (limit - used).coerceAtLeast(0L)

    /** How much of the limit is used, 0..1. */
    val share: Float get() = if (limit > 0) (used.toDouble() / limit.toDouble()).coerceIn(0.0, 1.0).toFloat() else 0f
}

@KeepGeneratedSerializer
@Serializable(with = MetricSampleSerializer::class)
data class MetricSample(
    val t: Long,
    val cpu: Double? = null,
    val cores: List<Double>? = null,
    val load: Double? = null,
    @SerialName("mem_used") val memUsed: Long? = null,
    @SerialName("mem_total") val memTotal: Long? = null,
    @SerialName("swap_used") val swapUsed: Long? = null,
    @SerialName("swap_total") val swapTotal: Long? = null,
    @SerialName("net_rx") val netRx: Double? = null,
    @SerialName("net_tx") val netTx: Double? = null,
    @SerialName("disk_used") val diskUsed: Long? = null,
    @SerialName("disk_total") val diskTotal: Long? = null,
    @SerialName("battery_percent") val batteryPercent: Double? = null,
    @SerialName("battery_charging") val batteryCharging: Boolean? = null,
    @SerialName("temp_c") val tempC: Double? = null,
    /** What keeps the computer from running Agents now (#20496); null from older nodes and hubs and when nothing does. */
    val problems: List<MachineProblem>? = null,
)

/** History memory, disk and swap values are bytes, not percentages. */
@KeepGeneratedSerializer
@Serializable(with = MetricPointSerializer::class)
data class MetricPoint(
    val t: Long,
    val gap: Boolean = false,
    val cpu: Double? = null,
    val load: Double? = null,
    val mem: Double? = null,
    val swap: Double? = null,
    val rx: Double? = null,
    val tx: Double? = null,
    val disk: Double? = null,
    @SerialName("battery_percent") val batteryPercent: Double? = null,
    @SerialName("temp_c") val tempC: Double? = null,
)

@KeepGeneratedSerializer
@Serializable(with = UsageTokensSerializer::class)
data class UsageTokens(
    @SerialName("in") val input: Long = 0L,
    @SerialName("cache_write") val cacheWrite: Long = 0L,
    @SerialName("cache_read") val cacheRead: Long = 0L,
    @SerialName("out") val output: Long = 0L,
    @SerialName("req") val requests: Long = 0L,
) {
    val total: Long get() = input + cacheWrite + cacheRead + output

    val hitRate: Double?
        get() {
            val denom = input + cacheWrite + cacheRead
            return if (denom > 0L) cacheRead.toDouble() / denom.toDouble() else null
        }

    operator fun plus(other: UsageTokens) = UsageTokens(
        input = input + other.input,
        cacheWrite = cacheWrite + other.cacheWrite,
        cacheRead = cacheRead + other.cacheRead,
        output = output + other.output,
        requests = requests + other.requests,
    )
}

@KeepGeneratedSerializer
@Serializable(with = MachineUsageCardSerializer::class)
data class MachineUsageCard(
    val today: UsageTokens = UsageTokens(),
    @SerialName("per_minute") val perMinute: Long = 0L,
    val recent: List<Long> = emptyList(),
)

@KeepGeneratedSerializer
@Serializable(with = MachineMetricsSerializer::class)
data class MachineMetrics(
    @SerialName("machine_id") val machineId: String,
    val online: Boolean = false,
    val system: MachineSystem? = null,
    val latest: MetricSample? = null,
    val points: List<MetricPoint> = emptyList(),
    val usage: MachineUsageCard? = null,
)

@KeepGeneratedSerializer
@Serializable(with = MetricsDashboardSerializer::class)
data class MetricsDashboard(val machines: List<MachineMetrics> = emptyList(), val step: Int = 60)

@KeepGeneratedSerializer
@Serializable(with = MetricsHistorySerializer::class)
data class MetricsHistory(val metrics: MachineMetrics, val range: String = "1h", val step: Int = 10)

enum class MetricRange(val wire: String, val seconds: Long, val step: Int, val pollMillis: Long) {
    Hour("1h", 3600, 10, 10_000),
    SixHours("6h", 21600, 60, 60_000),
    Day("24h", 86400, 240, 60_000),
}

object UsageTokensSerializer : WireSerializer<UsageTokens>(UsageTokens.generatedSerializer())
object MachineUsageCardSerializer : WireSerializer<MachineUsageCard>(MachineUsageCard.generatedSerializer())
object MachineProblemSerializer : WireSerializer<MachineProblem>(MachineProblem.generatedSerializer())
object MetricSampleSerializer : WireSerializer<MetricSample>(MetricSample.generatedSerializer())
object MetricPointSerializer : WireSerializer<MetricPoint>(MetricPoint.generatedSerializer())
object MachineMetricsSerializer : WireSerializer<MachineMetrics>(MachineMetrics.generatedSerializer())
object MetricsDashboardSerializer : WireSerializer<MetricsDashboard>(MetricsDashboard.generatedSerializer())
object MetricsHistorySerializer : WireSerializer<MetricsHistory>(MetricsHistory.generatedSerializer())
