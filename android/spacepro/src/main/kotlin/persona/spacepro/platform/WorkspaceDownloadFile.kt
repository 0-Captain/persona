package persona.spacepro.platform

import java.io.Closeable
import java.io.File
import java.io.IOException
import java.io.OutputStream
import java.io.RandomAccessFile

/** The descriptor owns an unlinked cache file. Cancellation and process death leave no readable staging path. */
internal class WorkspaceDownloadFile(directory: File) : Closeable {
    private val file: RandomAccessFile
    var size = 0L
        private set

    init {
        val path = File.createTempFile("workspace-save-", null, directory)
        file = try { RandomAccessFile(path, "rw") } catch (failure: IOException) {
            val _ = path.delete()
            throw failure
        }
        if (!path.delete()) {
            file.close()
            throw IOException("Cannot unlink download staging file")
        }
    }

    fun append(chunk: ByteArray) {
        require(chunk.size in 1..32768)
        file.write(chunk)
        size += chunk.size
    }

    fun copyTo(output: OutputStream, cancelled: () -> Boolean) {
        file.seek(0)
        val buffer = ByteArray(64 * 1024)
        while (true) {
            if (cancelled()) throw IOException("Document closed")
            val count = file.read(buffer)
            if (count < 0) return
            output.write(buffer, 0, count)
        }
    }

    override fun close() = file.close()

    companion object {
        fun displayName(raw: String): String {
            val leaf = raw.replace('\\', '/').substringAfterLast('/').filterNot { it.isISOControl() }.trim().trimStart('.').trim()
            if (leaf.isEmpty()) return "download"
            if (leaf.toByteArray().size <= 200) return leaf
            val suffix = leaf.substringAfterLast('.', "").takeIf { it.isNotEmpty() && it.toByteArray().size <= 24 }?.let { ".$it" }.orEmpty()
            val stem = leaf.removeSuffix(suffix)
            val room = 200 - suffix.toByteArray().size
            val head = StringBuilder()
            var used = 0
            for (point in stem.codePoints().toArray()) {
                val bytes = String(Character.toChars(point)).toByteArray().size
                if (used + bytes > room) break
                head.appendCodePoint(point)
                used += bytes
            }
            return head.toString() + suffix
        }
    }
}
