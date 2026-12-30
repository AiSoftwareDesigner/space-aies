// Background Service Worker for Web-Bot Automation Bridge
// Communicates with local Relay via WebSocket on 127.0.0.1:8792

const WS_URL = "ws://127.0.0.1:8792/bridge";
let socket = null;
let connecting = false;

function connectBridge() {
  if (connecting) return;
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
    return;
  }
  connecting = true;
  try {
    socket = new WebSocket(WS_URL);
    socket.onopen = () => {
      connecting = false;
      console.log("[Web-Bot Bridge] Connected to local Relay WebSocket");
      try {
        socket.send(JSON.stringify({ action: "ping", role: "extension", ts: Date.now() }));
      } catch (_) {}
    };
    socket.onmessage = async (event) => {
      try {
        const data = JSON.parse(event.data);
        if (data.action === "inject_message") {
          let response = { ok: false, error: "no_tab" };
          try {
            const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
            const tab = tabs && tabs[0];
            if (tab && tab.id) {
              response = await new Promise((resolve) => {
                chrome.tabs.sendMessage(tab.id, data, (resp) => {
                  if (chrome.runtime.lastError) {
                    resolve({ ok: false, error: chrome.runtime.lastError.message });
                  } else {
                    resolve(resp || { ok: false, error: "empty_response" });
                  }
                });
              });
            }
          } catch (err) {
            response = { ok: false, error: String(err) };
          }
          if (socket && socket.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify({ correlation_id: data.correlation_id, result: response }));
          }
        } else if (data.action === "pong" || data.action === "ping") {
          // keep-alive traffic
        }
      } catch (err) {
        console.error("[Web-Bot Bridge] Error processing message:", err);
      }
    };
    socket.onclose = () => {
      connecting = false;
      socket = null;
      setTimeout(connectBridge, 3000);
    };
    socket.onerror = () => {
      connecting = false;
      try {
        socket && socket.close();
      } catch (_) {}
    };
  } catch (e) {
    connecting = false;
    setTimeout(connectBridge, 5000);
  }
}

chrome.runtime.onInstalled.addListener(connectBridge);
chrome.runtime.onStartup.addListener(connectBridge);
connectBridge();

// MV3 SW can be suspended; poke every minute so the WS is re-established.
try {
  chrome.alarms.create("bridge-keepalive", { periodInMinutes: 1 });
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name === "bridge-keepalive") connectBridge();
  });
} catch (_) {}
