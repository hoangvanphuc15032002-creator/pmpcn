# NVR Management System - API Interaction Flows & RBAC Specification

This document details the architectural API flows, authentication protocols, and Role-Based Access Control (RBAC) authorization matrix.

---

## 1. Role-Based Access Control (RBAC) Matrix

| Endpoint | Method | Description | `SUPER_ADMIN` | `ADMIN` | `MANAGER` | `USER` |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: |
| `/api/v1/auth/login` | `POST` | Authenticate & obtain JWT | ✅ | ✅ | ✅ | ✅ |
| `/api/v1/auth/me` | `GET` | View current user profile | ✅ | ✅ | ✅ | ✅ |
| `/api/v1/users` | `GET` | List all users | ✅ | ❌ | ❌ | ❌ |
| `/api/v1/users` | `POST` | Create new user with role | ✅ | ❌ | ❌ | ❌ |
| `/api/v1/users/{id}` | `GET` | Retrieve user details | ✅ | ❌ | ❌ | ❌ |
| `/api/v1/users/{id}` | `PUT` | Update user / change role | ✅ | ❌ | ❌ | ❌ |
| `/api/v1/users/{id}` | `DELETE` | Delete user account | ✅ | ❌ | ❌ | ❌ |
| `/api/v1/nvrs` | `GET` | List & filter NVR devices | ✅ | ✅ | ✅ | ✅ |
| `/api/v1/nvrs/{id}` | `GET` | View NVR details & disks | ✅ | ✅ | ✅ | ✅ |
| `/api/v1/nvrs` | `POST` | Add Dahua NVR config | ✅ | ✅ | ❌ | ❌ |
| `/api/v1/nvrs/{id}` | `PUT` | Modify NVR IP/Port/Auth | ✅ | ✅ | ❌ | ❌ |
| `/api/v1/nvrs/{id}` | `DELETE` | Delete NVR configuration | ✅ | ✅ | ❌ | ❌ |
| `/api/v1/nvrs/{id}/poll` | `POST` | Immediate manual health check | ✅ | ✅ | ❌ | ❌ |
| `/api/v1/nvrs/test-connection` | `POST` | Test connection before save | ✅ | ✅ | ❌ | ❌ |
| `/api/v1/dashboard/stats` | `GET` | Aggregate system metrics | ✅ | ✅ | ✅ | ❌ |
| `/api/v1/dashboard/events` | `GET` | Query alert log history | ✅ | ✅ | ✅ | ❌ |
| `/api/v1/dashboard/events/{id}/resolve`| `PATCH` | Acknowledge & resolve alert | ✅ | ✅ | ✅ | ❌ |

---

## 2. Authentication & Authorization Flow

```
[ Client / Web UI ]                    [ FastAPI Backend ]                 [ PostgreSQL ]
         |                                      |                                 |
         | --- 1. POST /api/v1/auth/login ----> |                                 |
         |    {username, password}              | --- 2. Query user & hash -----> |
         |                                      | <--- 3. Return user record ---- |
         |                                      |                                 |
         |                                      | --- 4. Verify bcrypt hash       |
         |                                      | --- 5. Generate signed JWT      |
         | <--- 6. Return Bearer Token -------- |                                 |
         |                                      |                                 |
         | --- 7. Request with Header --------> |                                 |
         |    Authorization: Bearer <token>     | --- 8. Decode JWT & check exp   |
         |                                      | --- 9. Check RoleChecker(roles) |
         | <--- 10. 200 OK or 403 Forbidden --- |                                 |
```

### Authorization Header
All protected API endpoints require the standard HTTP Authorization header:
```http
Authorization: Bearer <access_token>
```

---

## 3. NVR Health Check & Polling Flow

```
[ Scheduled arq Worker ]             [ Dahua NVR Device ]            [ PostgreSQL ]        [ Telegram API ]
         |                                   |                             |                      |
         | --- 1. Triggered every 5 min      |                             |                      |
         | --- 2. Fetch active NVR list ---------------------------------> |                      |
         | <--- 3. Returns NVR records ----------------------------------- |                      |
         |                                   |                             |                      |
         | --- 4. HTTP Digest Auth GET ----> |                             |                      |
         |    /cgi-bin/magicBox.cgi          |                             |                      |
         | <--- 5. Returns System Info ----- |                             |                      |
         |                                   |                             |                      |
         | --- 6. Parallel GET ------------> |                             |                      |
         |    /cgi-bin/storageDevice.cgi     |                             |                      |
         |    /cgi-bin/eventManager.cgi      |                             |                      |
         | <--- 7. Returns HDD & Video Loss- |                             |                      |
         |                                   |                             |                      |
         | --- 8. Compare old vs new state   |                             |                      |
         | --- 9. If state change or error ------------------------------> | (Save EventLog)      |
         |                                                                 |                      |
         | --- 10. If critical alert -----------------------------------------------------------> | (Send Alert)
         | --- 11. Update NVR state, last_polled_at ---------------------> | (Update NVR table)
```

---

## 4. Error Responses Schema

All errors return a standardized unified JSON structure:
```json
{
  "success": false,
  "error": {
    "code": "NVR_NOT_FOUND",
    "message": "NVR with identifier '12' was not found.",
    "details": {
      "entity": "NVR",
      "identifier": "12"
    }
  }
}
```

