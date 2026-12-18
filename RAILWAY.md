# Run Maildesk on Railway

Deploy the extracted `Maildesk` folder as one Railway service. This is the folder with the `Dockerfile`.

1. Connect a GitHub repository containing the extracted files, or run `railway up` from the `Maildesk` folder with the Railway CLI. If the repository contains `Maildesk` as a subfolder, set the Railway service’s root directory to `/Maildesk`.
2. Keep one replica. Both readers share the service and listen on Railway’s `PORT`.
3. In **Settings → Networking → Public Networking**, select **Generate Domain** and use the resulting HTTPS domain.

## Enable saved profiles and the admin page

Create a MongoDB database connection with TLS, such as a MongoDB Atlas `mongodb+srv://` connection. Use a database user with read/write access to the Maildesk database. Add these four variables in the Railway Maildesk service’s **Variables** tab and deploy the changes.

| Variable | Value |
| --- | --- |
| `MONGODB_URI` | The TLS-enabled MongoDB connection URI. |
| `MAILDESK_DATA_KEY` | The encryption key generated below. Keep this value stable across deployments and back it up separately from MongoDB. |
| `MAILDESK_ADMIN_PATH` | A path such as `/team-admin`, or the full HTTPS address ending in that path. Maildesk uses the path on the deployed service. |
| `MAILDESK_ADMIN_PASSWORD` | Your admin password, 6 to 256 characters. Letters, digits, and symbols can be used in any combination. |
| `MAILDESK_ADMIN_USERNAME` | Optional admin username. Defaults to `admin`. |

Maildesk uses the `maildesk` database by default. Set `MAILDESK_MONGO_DB` if you want a different database name.

Generate the data key once in your own terminal. If the deployment log says `MAILDESK_DATA_KEY` is missing, open the **Variables** tab on the Maildesk service, paste the output as that variable’s value, and deploy the staged changes. Copy the whole value, including the final `=`.

Windows PowerShell can generate it directly.

```powershell
$maildeskKey = New-Object byte[] 32
$maildeskRng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
try { $maildeskRng.GetBytes($maildeskKey) } finally { $maildeskRng.Dispose() }
[Convert]::ToBase64String($maildeskKey).Replace('+', '-').Replace('/', '_')
```

If you have Python installed, this command produces the same key format.

```sh
python -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

Keep the original key when moving or redeploying the service. It protects saved mailbox credentials and is used to verify access codes.

### Manage users

Open your configured admin URL directly and enter the admin username and password. For example, if `MAILDESK_ADMIN_PATH=/team-admin`, open `https://<your-domain>/team-admin`.

Maildesk rejects common short admin passwords and repeated-character values. Short admin passwords use a tighter retry limit across the service.

- Create a user by entering a name. Leave the code field blank for a random code, or set your own 6–128 character code. Letters, digits, periods, underscores, tildes and hyphens are accepted. A code can consist entirely of digits, including a leading zero. Short numeric codes have a tighter retry limit across the service.
- To use a six-character code, leave the code field blank and select **Add with a 6-character code** or **Generate a 6-character code**. Maildesk generates the code and throttles sign-in attempts for short codes across the service.
- Copy the code after creating a user or replacing their code. Codes are displayed once. Refreshing the confirmation page leaves the saved code intact.
- Replacing a code or disabling access invalidates that user’s existing browser sessions and preserves their saved accounts.
- **Delete user** permanently removes that user’s Maildesk profile, saved accounts, and settings after confirmation. It signs the user out on every device. Mailboxes saved by other users stay in their profiles.
- Edit `MAILDESK_ADMIN_PATH` and deploy the variable change to move the page. Only the new path serves the admin panel after the deployment switches. Changing the path, admin username, or admin password requires signing in again as admin.

### Use saved profiles

1. Open the public Maildesk HTTPS link and enter your access code.
2. Add Gmail or Outlook accounts normally. Each profile has its own saved accounts and sync settings. Two users can import the same mailbox using valid credentials. Removing it from one profile leaves the other profile alone.
3. Refresh, switch readers, open another tab, or restart the browser in the same browser profile. The browser stays signed in through ordinary use, including Railway redeploys. Another browser profile requires its own first sign-in. Use **Sign out** on a shared browser to end that browser’s session across tabs. Browser cookies can be cleared or expire after extended inactivity.

MongoDB stores encrypted mailbox credentials, profile settings, and sign-in records. Gmail uses App Passwords. Saved Outlook connections use the client ID and OAuth refresh token. The Outlook password field can be empty and is discarded in saved profiles. Maildesk fetches up to 10 recent messages per mailbox into temporary runtime storage.

To download `email|pass` from your original Outlook account list, open **Outlook → Settings → Export email|pass** and paste or upload the list. The export includes entries with passwords and omits the OAuth fields.

## Temporary mode

If all four profile variables are unset, Maildesk uses the existing temporary mode. Each tab has its own accounts, settings, and messages. Closing a tab clears its data after a short grace period. If the browser cannot report the close, the data expires after 10 minutes without contact. A service restart clears all temporary accounts. A partial profile configuration stops startup and reports the missing variables.

The Railway copy connects directly to Gmail and Microsoft. The Windows copy supports its existing Outlook proxy settings. Railway’s temporary SQLite files use RAM-backed storage. For very large imports, increase `RAILWAY_SHM_SIZE_BYTES` and redeploy.

## Railway documentation

- [Deploying with the Railway CLI](https://docs.railway.com/cli/deploying)
- [Generate a public domain](https://docs.railway.com/networking/public-networking)
- [Railway service variables](https://docs.railway.com/variables)
