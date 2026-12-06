# Extreme & Change Analytics Lab on AWS (Linux + Microsoft SQL Server)

The app runs on Linux (Ubuntu 24.04) on an EC2 server. The report history database stays on
Microsoft SQL Server, using Amazon RDS for SQL Server (AWS runs SQL Server for you: patches, backups).

```
 your PC ──ssh/scp──►  EC2  Ubuntu 24.04                          RDS  SQL Server
 (4_deploy_to_aws.ps1)   nginx :80/:443 ──► app (waitress :5100) ──1433──►  PBI_Projects
 users ──https──►        app.titaniumanalyses.com                   (private, not on the internet)
```

Files in this folder:

| File | Where it runs | What it does |
|---|---|---|
| `4_deploy_to_aws.ps1` | your PC (a copy is also next to `2_make_package.ps1`) | setup, settings upload, deploy, check, rollback, all over SSH |
| `aws_setup_server.sh` | server, once | Python, ODBC Driver 18, nginx, service, firewall, HTTPS |
| `aws_deploy.sh` | server, every deploy | backup → install → restart → checks → automatic rollback |
| `config.local.aws.example` | template | the server's private settings (`[history]` for RDS) |

You type no passwords into these scripts. The EC2 key file (`.pem`) signs you in. Passwords
for the app, SQL Server and email are only in `config.local.ini` on the server.

---

## A. Create the AWS resources (AWS console, once)

Use one region for everything (for example **US East (N. Virginia) us-east-1**).

### 1. EC2 server for the app
EC2 → **Launch instance**:
- **Name:** `tal-app`
- **AMI:** Ubuntu Server **24.04 LTS** (64-bit x86)
- **Type:** `t3.medium` (2 vCPU, 4 GB) is the minimum; `t3.large` (8 GB) is better for 100k-row files
- **Key pair:** create one, type RSA, `.pem`. Save it as `C:\keys\tal-aws.pem` (AWS gives it only once).
- **Network:** create a security group `tal-app-sg` with:
  - SSH (22) from **My IP**
  - HTTP (80) and HTTPS (443) from **Anywhere**
- **Storage:** 30 GB gp3

Then EC2 → **Elastic IPs** → Allocate → **Associate** it with `tal-app`. This fixed address is the
`-Server` value below and the address your domain will point to.

### 2. RDS for SQL Server (the history database)
RDS → **Create database** → Standard create:
- **Engine:** Microsoft SQL Server, **license included**
- **Edition:**
  - **Express**: free licence, but at most **10 GB per database**. Check the size first:
    on the Windows server run `USE PBI_Projects; EXEC sp_spaceused;`
  - **Standard**: no size limit, but higher cost.
- **Version:** the **same or newer** than the Windows SQL Server (`SELECT @@VERSION;`).
  A backup cannot be restored on an older version.
- **Instance:** `db.t3.small` or larger; storage 20 GB+ gp3
- **Master username:** `admin` (choose a password; keep it in your password manager)
- **Connectivity:** same VPC as `tal-app`; **Public access: No**; new security group `tal-db-sg`
- After it is created, edit `tal-db-sg` → inbound **MSSQL (1433)**, source = security group **`tal-app-sg`**
  (only the app server can reach the database).
- Copy the **Endpoint** (for example `tal-db.abc123.us-east-1.rds.amazonaws.com`).

---

## B. Set up the server (from your PC, once)

In PowerShell, in the `extreme_analytics_lab` folder:

```powershell
.\4_deploy_to_aws.ps1 -Server <Elastic IP> -Key C:\keys\tal-aws.pem -Setup
```

This installs Python, **Microsoft ODBC Driver 18 + sqlcmd**, nginx, the `extreme-analytics`
service and the firewall. You can run it again safely.

---

## C. Move the database PBI_Projects to RDS (once)

**1. Back up on the Windows server (SSMS):**
```sql
BACKUP DATABASE PBI_Projects TO DISK = 'C:\download\PBI_Projects_move.bak' WITH COMPRESSION, CHECKSUM, INIT;
```

**2. Upload the .bak to S3.** S3 → Create bucket `tal-sql-backups-<something unique>` (same region),
then upload `PBI_Projects_move.bak`.

**3. Allow RDS to read it (once).** RDS → **Option groups** → Create:
- engine = your SQL Server edition and version
- **Add option** `SQLSERVER_BACKUP_RESTORE` → *Create a new IAM role* → choose the S3 bucket
- RDS → your database → **Modify** → Option group = the new one → Apply immediately

**4. Restore.** On the EC2 server, run sqlcmd (installed by the setup) as the RDS master user:
```bash
ssh -i C:\keys\tal-aws.pem ubuntu@<Elastic IP>
sqlcmd -S <RDS endpoint>,1433 -U admin -C -Q "exec msdb.dbo.rds_restore_database @restore_db_name='PBI_Projects', @s3_arn_to_restore_from='arn:aws:s3:::<bucket>/PBI_Projects_move.bak';"
sqlcmd -S <RDS endpoint>,1433 -U admin -C -Q "exec msdb.dbo.rds_task_status @db_name='PBI_Projects';"
```
Run the second command until the status is `SUCCESS`. sqlcmd asks for the password; it is not
saved anywhere.

**5. Make the app's own login** (letters and numbers only in the password):
```bash
sqlcmd -S <RDS endpoint>,1433 -U admin -C -Q "CREATE LOGIN tal_app WITH PASSWORD = '<new password>';"
sqlcmd -S <RDS endpoint>,1433 -U admin -C -d PBI_Projects -Q "CREATE USER tal_app FOR LOGIN tal_app; ALTER ROLE db_datareader ADD MEMBER tal_app; ALTER ROLE db_datawriter ADD MEMBER tal_app; GRANT EXECUTE ON SCHEMA::ta TO tal_app; GRANT EXECUTE ON SCHEMA::stg TO tal_app;"
```
The app only reads and writes data and runs `ta.usp_LoadRawReadings` / `ta.usp_LoadAnalysisResults`.
It never needs `admin`.

*Starting fresh instead?* Create an empty database on RDS and run the scripts in
`database\tables` and `database\sql` (as when you rebuilt it on Windows) in place of steps 1–4.

**Anything else using PBI_Projects** (Power BI refreshes, other reports) must be pointed at the RDS
endpoint too, or keep the Windows copy for them.

---

## D. Server settings and first deploy

1. Copy `config.local.aws.example` to a private place on your PC (for example
   `C:\keys\config.local.aws.ini`, **not** in the project folder or Dropbox), then fill in:
   - `[server]` app password and secret key; leave `domain` empty for now
   - `[history]` the RDS endpoint, `tal_app` and its password
   - `[email]` and `[openai]` as on the Windows server
2. Send it to the server. It is installed as owner `tal`, readable by the app only:
   ```powershell
   .\4_deploy_to_aws.ps1 -Server <Elastic IP> -Key C:\keys\tal-aws.pem -UploadConfig C:\keys\config.local.aws.ini
   ```
3. Deploy the current package (build 40):
   ```powershell
   .\4_deploy_to_aws.ps1 -Server <Elastic IP> -Key C:\keys\tal-aws.pem
   ```
   The checks should end with **DEPLOYED build 40 - all checks passed** and `OK history database`.
4. Test in the browser at `http://<Elastic IP>`: log in, upload a file, run an analysis, open History.

---

## E. Domain and HTTPS (when the test is good)

1. At your DNS provider, change the **A record** of `app.titaniumanalyses.com` to the **Elastic IP**.
   The Windows server stops getting traffic once the change spreads, usually within an hour.
2. Get the certificate (free, renews itself):
   ```powershell
   .\4_deploy_to_aws.ps1 -Server <Elastic IP> -Key C:\keys\tal-aws.pem -Setup -Domain app.titaniumanalyses.com -Email ablake@sofannas.com
   ```
3. In `C:\keys\config.local.aws.ini` set `domain = app.titaniumanalyses.com`, then send it again with
   `-UploadConfig`. The app restarts and uses secure cookies on https.
4. Keep the Windows server for a week or two as a fallback, then cancel it.

---

## F. Every new build

```powershell
.\1_full_rebuild.ps1
.\2_make_package.ps1
.\4_deploy_to_aws.ps1 -Server <Elastic IP> -Key C:\keys\tal-aws.pem
```

| Need | Command |
|---|---|
| Only check the server | `.\4_deploy_to_aws.ps1 -Server <IP> -Key <pem> -Check` |
| Put the previous build back (keeps the current settings) | `.\4_deploy_to_aws.ps1 -Server <IP> -Key <pem> -Rollback` |
| App log | `ssh -i <pem> ubuntu@<IP> "sudo tail -50 /opt/extreme_analytics_lab/logs/server.log"` |
| Email log | `ssh -i <pem> ubuntu@<IP> "sudo tail -20 /opt/extreme_analytics_lab/logs/email.log"` |
| Restart the app | `ssh -i <pem> ubuntu@<IP> "sudo systemctl restart extreme-analytics"` |
| Edit settings on the server | `ssh -t -i <pem> ubuntu@<IP> "sudo nano /opt/extreme_analytics_lab/config.local.ini"`, then restart |

On the server:

| Path | Contents |
|---|---|
| `/opt/extreme_analytics_lab` | app, `.venv`, `config.local.ini`, `uploads`, `results`, `logs` |
| `/opt/tal_backups` | last 5 code backups and the deploy logs |

---

## Notes
- **Email:** AWS blocks port 25 on EC2. Ports 587 and 465 work, so keep `smtp_port = 587`.
- **Cost control:** EC2 and RDS bill by the hour while they run. Set a **budget alert** in
  AWS Billing → Budgets so a surprise shows up early.
- **Backups:** RDS keeps automatic daily backups (set retention to 7+ days). The app code is
  backed up on every deploy to `/opt/tal_backups`.
- **Line endings:** the `.sh` files must keep LF endings. `4_deploy_to_aws.ps1` fixes them on upload
  anyway, and `.gitattributes` in this folder keeps Git from changing them.
