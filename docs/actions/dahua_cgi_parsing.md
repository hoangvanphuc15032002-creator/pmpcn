# Dahua NVR HTTP CGI Integration & Response Parsing Guide

This guide describes how the NVR Management System communicates with Dahua Network Video Recorders (NVRs) using HTTP CGI endpoints and HTTP Digest Authentication.

---

## 1. Authentication Handshake (HTTP Digest Auth)

Dahua devices enforce HTTP Digest Authentication (RFC 2617 / RFC 7616) on all `/cgi-bin/` endpoints:

1. **Client Request without credentials:**
   ```http
   GET /cgi-bin/magicBox.cgi?action=getSystemInfo HTTP/1.1
   Host: 192.168.1.100:80
   ```
2. **NVR Response (401 Unauthorized):**
   ```http
   HTTP/1.1 401 Unauthorized
   WWW-Authenticate: Digest realm="Login to 4K0420PAZ00001", qop="auth", nonce="1234567890abcdef", opaque="..."
   ```
3. **Client Authenticated Request:**
   The backend computes the Digest MD5 signature:
   - `HA1 = MD5(username:realm:password)`
   - `HA2 = MD5(method:uri)`
   - `Response = MD5(HA1:nonce:nc:cnonce:qop:HA2)`
   Then re-sends the request with header:
   ```http
   Authorization: Digest username="admin", realm="Login to 4K0420PAZ00001", nonce="...", uri="/cgi-bin/magicBox.cgi?action=getSystemInfo", response="..."
   ```

---

## 2. Monitored Endpoints & Parsed Data Structures

### A. System & Hardware Info
- **URL:** `/cgi-bin/magicBox.cgi?action=getSystemInfo`
- **Method:** `GET`
- **Sample Raw Response:**
  ```properties
  deviceType=DHI-NVR4216-4KS2/I
  hardwareVersion=1.00
  serialNumber=6J04297PAZ71A23
  appBuildDate=2024-03-12 11:30:15
  processor=ARM Cortex-A7
  ```
- **Usage:** Validates device reachability and verifies device identity.

---

### B. Storage & Hard Drive Health (HDD State)
- **URL:** `/cgi-bin/storageDevice.cgi?action=getDeviceAllInfo`
- **Fallback URL:** `/cgi-bin/storageDevice.cgi?action=factory.getDeviceAllInfo`
- **Method:** `GET`
- **Sample Raw Response:**
  ```properties
  table.StorageDeviceAllInfo[0].Detail[0].Path=/dev/sda
  table.StorageDeviceAllInfo[0].Detail[0].Type=HDD
  table.StorageDeviceAllInfo[0].Detail[0].State=Normal
  table.StorageDeviceAllInfo[0].Detail[0].IsError=false
  table.StorageDeviceAllInfo[0].Detail[0].TotalBytes=4000787030016
  table.StorageDeviceAllInfo[0].Detail[0].UsedBytes=3750892000000
  table.StorageDeviceAllInfo[0].Detail[1].Path=/dev/sdb
  table.StorageDeviceAllInfo[0].Detail[1].Type=HDD
  table.StorageDeviceAllInfo[0].Detail[1].State=Error
  table.StorageDeviceAllInfo[0].Detail[1].IsError=true
  table.StorageDeviceAllInfo[0].Detail[1].TotalBytes=4000787030016
  table.StorageDeviceAllInfo[0].Detail[1].UsedBytes=0
  ```
- **Parsing Rule:**
  - Regular Expression: `r"table\.StorageDeviceAllInfo\[(\d+)\]\.Detail\[(\d+)\]\.(\w+)"`
  - Any disk where `State != "Normal"` or `IsError == true` triggers an immediate **`HDD_ERROR`** alert.

---

### C. Camera Video Loss Detection
- **Primary URL:** `/cgi-bin/eventManager.cgi?action=getState&table=LossDetect`
- **Method:** `GET`
- **Sample Raw Response:**
  ```properties
  table.LossDetect[0]=false
  table.LossDetect[1]=true
  table.LossDetect[2]=false
  table.LossDetect[3]=false
  ```
  *Note:* Dahua indices are 0-based. Index `[1]` represents Physical Camera Channel 2.
- **Parsing Rule:**
  - If value is `true` or `1`, channel is added to `offline_channels`.
  - Generates a **`VIDEO_LOSS`** warning event log and triggers Telegram alert.
  - When transitioning back from `true` to `false`, generates **`VIDEO_RESTORED`** event log.

### D. Remote IPC Connection Status (Fallback)
- **URL:** `/cgi-bin/remoteDeviceManager.cgi?action=getDeviceState`
- **Sample Raw Response:**
  ```properties
  channels[0].State=Connected
  channels[1].State=Disconnected
  channels[2].State=Connected
  ```
- **Parsing Rule:**
  - Any channel marked `Disconnected` or `ConnectFailed` indicates an offline IP camera.

