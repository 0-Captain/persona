package persona.spacepro.platform

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.nio.file.Files
import org.junit.Assert.*
import org.junit.Test

class WorkspaceDownloadFileTest {
    @Test
    fun stagedContentIsUnlinkedAndWritesExactBytesInBoundedChunks() {
        val dir = Files.createTempDirectory("workspace-download-test").toFile()
        try {
            WorkspaceDownloadFile(dir).use { file ->
                val payload = ByteArray(103123) { (it % 251).toByte() }
                var offset = 0
                while (offset < payload.size) {
                    val end = minOf(offset + 32768, payload.size)
                    file.append(payload.copyOfRange(offset, end)); offset = end
                }
                assertEquals(payload.size.toLong(), file.size)
                assertEquals(emptyList<String>(), dir.list()!!.toList())
                val output = ByteArrayOutputStream(); file.copyTo(output) { false }
                assertArrayEquals(payload, output.toByteArray())
                assertThrows(IllegalArgumentException::class.java) { file.append(ByteArray(32769)) }
                assertThrows(IOException::class.java) { file.copyTo(ByteArrayOutputStream()) { true } }
            }
        } finally { assertTrue(dir.delete()) }
    }

    @Test
    fun defaultNamesRetainUnicodeAndExtensionsWithoutDirectoriesOrControlCharacters() {
        assertEquals("春分图片.webp", WorkspaceDownloadFile.displayName("..\\prefix/春分图片.webp"))
        assertEquals("说明.txt", WorkspaceDownloadFile.displayName("\n说明.txt"))
        assertEquals("download", WorkspaceDownloadFile.displayName(".."))
        val long = WorkspaceDownloadFile.displayName("🌸".repeat(100) + ".png")
        assertTrue(long.endsWith(".png")); assertTrue(long.toByteArray().size <= 200)
    }
}
