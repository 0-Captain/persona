package persona.spacepro.ui

import android.annotation.SuppressLint
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import com.pico.spatial.ui.design.Button
import com.pico.spatial.ui.design.ButtonDefaults
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text
import com.pico.spatial.ui.design.TextField
import com.pico.spatial.ui.design.TitleBar
import persona.spacepro.R
import persona.spacepro.remote.RfbProtocol
import persona.spacepro.state.RemoteScreenTarget
import persona.spacepro.state.SpatialAppController

/**
 * Independent floating spatial Remote Screen / VNC WindowContainer (`persona_remote_screen_window`).
 * Surpasses visionOS (which blocks sample-buffer PiP) by rendering live hub-relayed `/screen/<machine>`
 * streams or direct LAN VNC targets in a dedicated Shared Space floating display.
 */
@Composable
fun RemoteScreenWindow(
    controller: SpatialAppController,
    modifier: Modifier = Modifier,
) {
    val state by controller.state.collectAsState()
    val target = state.remoteScreenTarget
    var reloadNonce by remember { mutableIntStateOf(0) }

    Column(modifier = modifier.fillMaxSize()) {
        TitleBar(
            title = {
                Text(
                    text = if (target != null) {
                        stringResource(R.string.spacepro_remote_screen_title, target.machineName)
                    } else {
                        stringResource(R.string.spacepro_open_remote_screen)
                    },
                    maxLines = 1,
                )
            },
            trailingActions = {
                if (target != null) {
                    Button(
                        onClick = controller::toggleRemoteScreenViewOnly,
                        size = ButtonDefaults.Small,
                        colors = ButtonDefaults.buttonColors(
                            containerColor = if (target.viewOnly) PicoTheme.colorScheme.fillSecondary else PicoTheme.colorScheme.fillPrimary,
                            contentColor = if (target.viewOnly) PicoTheme.colorScheme.labelPrimary else PicoTheme.colorScheme.labelPrimaryLight,
                        ),
                    ) {
                        Text(
                            text = stringResource(
                                if (target.viewOnly) R.string.spacepro_remote_screen_view_only
                                else R.string.spacepro_remote_screen_control,
                            ),
                            maxLines = 1,
                        )
                    }
                    Button(
                        onClick = { reloadNonce++ },
                        size = ButtonDefaults.Small,
                    ) {
                        Text(text = stringResource(R.string.spacepro_remote_screen_reconnect), maxLines = 1)
                    }
                }
            },
        )

        if (target == null) {
            Box(modifier = Modifier.weight(1f).fillMaxWidth().padding(32.dp), contentAlignment = Alignment.Center) {
                Text(
                    text = stringResource(R.string.spacepro_remote_screen_empty),
                    style = PicoTheme.typography.bodyLargeMultiline,
                    color = PicoTheme.colorScheme.labelSecondary,
                )
            }
            return
        }

        Box(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .padding(start = 24.dp, end = 24.dp, bottom = 20.dp),
        ) {
            val hubUrl = target.hubUrl
            val bearer = target.bearerToken
            if (!target.demoMode && !hubUrl.isNullOrBlank() && !bearer.isNullOrBlank()) {
                val streamUrl = remember(hubUrl, target.machineId, target.machineName, bearer, target.viewOnly, reloadNonce) {
                    RfbProtocol.buildHubScreenUrl(
                        hubBaseUrl = hubUrl,
                        machineId = target.machineId,
                        machineName = target.machineName,
                        token = bearer,
                        viewOnly = target.viewOnly,
                    )
                }
                HubRemoteScreenWebView(streamUrl = streamUrl, modifier = Modifier.fillMaxSize())
            } else {
                DemoRemoteScreenCanvas(
                    target = target,
                    onUpdateDirectVnc = controller::updateDirectVncAddress,
                    onConnectDirectVnc = { reloadNonce++ },
                )
            }
        }
    }
}

@SuppressLint("SetJavaScriptEnabled")
@Composable
private fun HubRemoteScreenWebView(streamUrl: String, modifier: Modifier = Modifier) {
    AndroidView(
        modifier = modifier.clip(RoundedCornerShape(18.dp)),
        factory = { context ->
            WebView(context).apply {
                settings.javaScriptEnabled = true
                settings.domStorageEnabled = true
                settings.mediaPlaybackRequiresUserGesture = false
                webViewClient = WebViewClient()
                loadUrl(streamUrl)
            }
        },
        update = { webView ->
            if (webView.url != streamUrl) {
                webView.loadUrl(streamUrl)
            }
        },
    )
}

@Composable
private fun DemoRemoteScreenCanvas(
    target: RemoteScreenTarget,
    onUpdateDirectVnc: (String) -> Unit,
    onConnectDirectVnc: () -> Unit,
) {
    val parsedVnc = remember(target.directVncAddress) { RfbProtocol.parseVncAddress(target.directVncAddress) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .clip(RoundedCornerShape(18.dp))
            .background(SpatialAccents.TerminalSurface)
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Text(
            text = stringResource(R.string.spacepro_remote_screen_demo_note),
            style = PicoTheme.typography.bodyMediumMultiline,
            color = SpatialAccents.TerminalText,
        )

        Column(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .clip(RoundedCornerShape(14.dp))
                .background(SpatialAccents.NeutralSurface)
                .padding(18.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = target.machineName,
                style = PicoTheme.typography.titleMedium,
                color = SpatialAccents.TerminalPrompt,
            )
            Text(
                text = RfbProtocol.CLIENT_VERSION_3_8.trim(),
                style = PicoTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                color = SpatialAccents.WorkingGreen,
            )
            if (parsedVnc != null) {
                Text(
                    text = "${parsedVnc.host}:${parsedVnc.port}",
                    style = PicoTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                    color = SpatialAccents.TerminalText,
                )
            }
        }

        Spacer(modifier = Modifier.height(4.dp))
        Text(
            text = stringResource(R.string.spacepro_remote_screen_direct_vnc_label),
            style = PicoTheme.typography.labelMedium,
            color = PicoTheme.colorScheme.labelSecondary,
        )
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            TextField(
                value = target.directVncAddress,
                onValueChange = onUpdateDirectVnc,
                modifier = Modifier.weight(1f),
                singleLine = true,
            )
            Button(
                onClick = onConnectDirectVnc,
                enabled = parsedVnc != null,
                size = ButtonDefaults.Small,
            ) {
                Text(text = stringResource(R.string.spacepro_remote_screen_connect_vnc), maxLines = 1)
            }
        }
    }
}
