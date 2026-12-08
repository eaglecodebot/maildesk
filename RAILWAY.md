# Run Maildesk on Railway

Deploy the extracted `Maildesk` folder as one Railway service. This is the folder with the `Dockerfile`.

1. Connect a GitHub repository containing the extracted files, or run `railway up` from the `Maildesk` folder with the Railway CLI. If the repository contains `Maildesk` as a subfolder, use `/Maildesk` as the Railway service’s root directory.
2. Keep the service on a single replica. All readers run on the same Railway service and listen on Railway’s `PORT`.
3. When the deployment is running, open the service’s **Settings → Networking → Public Networking** and select **Generate Domain**. Share the HTTPS address that Railway gives you.

Railway uses the included Dockerfile. A database service, volume, and mailbox credentials in Railway variables are unnecessary. If large imports run out of shared memory, increase `RAILWAY_SHM_SIZE_BYTES` and redeploy. For example, `268435456` allocates a 256 MiB limit for the RAM-backed filesystem.

## Use Maildesk

Open the HTTPS address in a current browser. Pick Gmail or Outlook and import the accounts you want. Each tab has its own accounts, messages, and settings. Refreshing the page or switching readers in that tab keeps its accounts. Each reader automatically syncs its imported accounts and keeps up to 10 recent messages per account.

A new tab starts empty. After a tab closes, the server stops its sync and discards its data after a short grace period for navigation. If a browser crashes, loses its connection, or suspends the tab and can't report the close, the server expires the data after 10 minutes without contact. A service restart or redeploy clears all active accounts.

The Railway copy connects directly to Gmail and Microsoft. The Windows copy still supports its existing Outlook proxy settings.

## Railway documentation

- [Deploying with the Railway CLI](https://docs.railway.com/cli/deploying)
- [Generate a public domain](https://docs.railway.com/networking/public-networking)
- [Railway configuration variables](https://docs.railway.com/variables/reference)
