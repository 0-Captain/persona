package persona.spacepro.platform

import android.app.Activity
import android.content.ContentResolver
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.os.ParcelFileDescriptor
import android.os.Process
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import android.util.Base64
import android.webkit.WebView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.webkit.JavaScriptReplyProxy
import androidx.webkit.WebMessageCompat
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import org.json.JSONObject
import persona.spacepro.R
import java.io.IOException
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

internal fun LaunchActivity.hasWorkspaceGrant(uri: Uri, mode: Int): Boolean {
    val authority = uri.authority
    if (uri.scheme != ContentResolver.SCHEME_CONTENT || authority.isNullOrBlank() || authority != uri.host) return false
    return try {
        packageManager.resolveContentProvider(authority, 0)?.applicationInfo?.uid != Process.myUid() &&
            checkUriPermission(uri, Process.myPid(), Process.myUid(), mode) == PackageManager.PERMISSION_GRANTED
    } catch (_: SecurityException) { false }
}

/** Streams the official page's download into a private file before the person chooses a destination. */
internal class WorkspaceWebDownloads(private val view: WebView, origin: String, private val trusted: (String) -> Boolean) {
    private class Save(val id: String, val doc: String, val host: LaunchActivity, val reply: JavaScriptReplyProxy) {
        val cancelled = AtomicBoolean()
        val worker = Executors.newSingleThreadExecutor()
        var staged: WorkspaceDownloadFile? = null
        var busy = false
        var cancelPicker: (() -> Unit)? = null
    }

    private val main = Handler(Looper.getMainLooper())
    private var active: Save? = null

    init {
        if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            WebViewCompat.addWebMessageListener(view, "personaSpaceProSave", setOf(origin.trimEnd('/'))) { _, message, source, mainFrame, reply ->
                if (mainFrame && trusted(source.toString()) && message.type == WebMessageCompat.TYPE_STRING) {
                    message.data?.takeIf { it.length <= 65536 }?.let { receive(it, reply) }
                }
            }
        }
    }

    fun invalidate(url: String? = null) {
        active?.takeIf { it.doc != url }?.let { finish(it, "cancel") }
    }

    private fun receive(raw: String, reply: JavaScriptReplyProxy) {
        val item = try { JSONObject(raw) } catch (_: org.json.JSONException) { return }
        val id = item.optString("id")
        if (!ID.matches(id)) return
        val doc = item.optString("doc")
        if (view.url != doc || !trusted(doc)) { send(reply, id, "cancel"); return }
        val op = item.optString("op")
        val job = active
        if (op == "begin") {
            val host = LaunchActivity.workspaceHost()
            if (job != null || host == null || !trusted(item.optString("url").removePrefix("blob:"))) {
                send(reply, id, "cancel")
                return
            }
            val save = Save(id, doc, host, reply)
            active = save
            work(save, { save.staged = WorkspaceDownloadFile(host.cacheDir) }) { send(reply, id, "ready") }
            return
        }
        if (job == null || job.id != id || job.doc != doc) return
        if (op == "cancel" || op == "error") { finish(job, op); return }
        if (job.busy || job.cancelPicker != null) { finish(job, "error"); return }
        when (op) {
            "chunk" -> work(job, { job.staged!!.append(Base64.decode(item.getString("data"), Base64.NO_WRAP)) }) { send(reply, id, "ready") }
            "finish" -> {
                if (job.staged?.size != item.optLong("bytes", -1)) { finish(job, "error"); return }
                val name = WorkspaceDownloadFile.displayName(item.optString("name"))
                val type = item.optString("mime").substringBefore(';').trim().takeIf(MIME::matches) ?: "application/octet-stream"
                val picker = ActivityResultContracts.CreateDocument(type).createIntent(job.host, name).addCategory(Intent.CATEGORY_OPENABLE)
                job.cancelPicker = job.host.launchForWorkspace(ActivityResultContracts.StartActivityForResult(), picker) { result ->
                    if (active !== job) return@launchForWorkspace
                    val data = result?.data
                    val uri = data?.data
                    if (view.url != job.doc || result?.resultCode != Activity.RESULT_OK || data == null || uri == null) {
                        finish(job, "cancel")
                    } else if (data.flags and Intent.FLAG_GRANT_WRITE_URI_PERMISSION == 0 || !job.host.hasWorkspaceGrant(uri, Intent.FLAG_GRANT_WRITE_URI_PERMISSION)) {
                        finish(job, "error")
                    } else work(job, { write(job, uri) }) { finish(job, "saved") }
                }
            }
            else -> finish(job, "error")
        }
    }

    private fun write(job: Save, uri: Uri) {
        val resolver = job.host.contentResolver
        val empty = runCatching { resolver.query(uri, arrayOf(OpenableColumns.SIZE), null, null, null)?.use {
            it.moveToFirst() && !it.isNull(0) && it.getLong(0) == 0L
        } }.getOrNull() == true
        if (job.cancelled.get()) throw IOException("Document closed")
        val destination = resolver.openFileDescriptor(uri, "wt") ?: throw IOException("Unavailable destination")
        val stream = ParcelFileDescriptor.AutoCloseOutputStream(destination)
        try {
            job.staged!!.copyTo(stream, job.cancelled::get)
            stream.flush()
            stream.close()
        } catch (failure: Exception) {
            val _ = runCatching { destination.closeWithError("Download interrupted") }
            val _ = runCatching { stream.close() }
            if (empty) { val _ = runCatching { DocumentsContract.deleteDocument(resolver, uri) } }
            throw failure
        }
    }

    private fun work(job: Save, operation: () -> Unit, done: () -> Unit) {
        job.busy = true
        job.worker.execute {
            val success = try { if (!job.cancelled.get()) operation(); true } catch (_: Exception) { false }
            main.post {
                if (active === job) {
                    job.busy = false
                    if (!success) finish(job, "error") else if (view.url != job.doc) finish(job, "cancel") else done()
                }
            }
        }
    }

    private fun finish(job: Save, status: String) {
        if (active !== job) return
        active = null
        job.cancelled.set(true)
        job.cancelPicker?.invoke()
        job.worker.execute { val _ = runCatching { job.staged?.close() } }
        job.worker.shutdown()
        send(job.reply, job.id, status)
        if (status == "error") Toast.makeText(job.host, R.string.spacepro_web_save_error, Toast.LENGTH_LONG).show()
    }

    private fun send(reply: JavaScriptReplyProxy, id: String, status: String) {
        // A closed main frame can disappear before Android receives the late system result.
        val _ = runCatching { reply.postMessage(JSONObject().put("id", id).put("status", status).toString()) }
    }

    companion object {
        private val ID = Regex("[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}")
        private val MIME = Regex("[a-zA-Z0-9.+_-]+/[a-zA-Z0-9.+_-]+")
    }
}
