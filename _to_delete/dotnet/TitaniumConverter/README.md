# Titanium File Converter (.NET 8)

The Utility-tab **File converter** of the Extreme & Change Analytics Lab as a stand-alone
ASP.NET Core 8 web app. No Python is needed. It uses the same HTTP API (`/api/converter/*`) and
the same page script as the Python app, and the same history database (PBI_Projects, schemas `ta` / `stg`).

## Solution layout (Clean Architecture)

| Project | Role | Depends on |
|---|---|---|
| `Titanium.Converter.Core` | Models, parsing, mapping rules (Strategy + Factory), `ConversionEngine`, `MappingSuggester`, `DbMappingEnricher`, `ConverterService` (Facade), ports `IWorkbookReader` / `IWorkbookWriter` / `IHistoryRepository` | nothing |
| `Titanium.Converter.Infrastructure` | Adapters: ClosedXML Excel reader/writer, CSV reader, `CachingWorkbookReader` (Decorator), `SqlHistoryRepository` (Dapper + SqlBulkCopy), DI wiring | Core, ClosedXML, Dapper, Microsoft.Data.SqlClient |
| `Titanium.Converter.Web` | ASP.NET Core host: minimal-API endpoints, upload store, page (`wwwroot`), settings, IIS `web.config` | Core, Infrastructure |
| `Titanium.Converter.Tests` | xUnit: values, parsing, rules, suggestions, DB enrichment, Excel/CSV round trips, the HTTP API end to end | all |

## Requirements

* Visual Studio 2022 **17.8 or newer** with the *ASP.NET and web development* workload (it installs the .NET 8 SDK).
* Packages come from nuget.org on the first build.
* Optional: SQL Server with the history database at **v1.2** (for dropdowns, auto-fill per SensorID,
  outside temperature from the DB and "Save to history database").

## Run in Visual Studio

1. Open `TitaniumConverter.sln`.
2. Right-click **Titanium.Converter.Web** → *Set as Startup Project*.
3. Press **F5**. The browser opens <http://127.0.0.1:5200>.
4. *Test → Run All Tests* (Test Explorer) runs the xUnit suite.

Command line: `dotnet build`, `dotnet test`, `dotnet run --project src/Titanium.Converter.Web`.

## Settings (`appsettings.json`)

| Setting | Default | Meaning |
|---|---|---|
| `Converter:OutputFolder` | `converted` | Where results are saved (relative = next to the app) |
| `Converter:AllowAnyFolder` | `true` (PC), `false` in Production | May the page choose another folder |
| `Converter:MaxUploadMb` | `50` | Largest upload |
| `Converter:RequireWindowsAuthentication` | `false` (PC), `true` in Production | Windows sign-in for every request |
| `History:Enabled` | `false` (`true` in Development) | Use the history database |
| `History:ConnectionString` | Windows sign-in to PBI_Projects | Connection to the history DB |

Keep passwords out of `appsettings.json`. When SQL sign-in is needed, use
*right-click the Web project → Manage User Secrets* on the PC, or the environment variable
`History__ConnectionString` on the server.

The database must be at v1.2 (`ta.usp_LoadRawReadings`, `stg.RawReading` with `OutsideTempText`,
the Customer / Address / Network Id / Sensor location columns). The app reads the dropdown values and
writes converted files exactly as the Python app does: one `ta.SourceFile` per sensor, rows staged into
`stg.RawReading` with SqlBulkCopy, then `EXEC ta.usp_LoadRawReadings`, one transaction per sensor.
A file already stored (same SHA-256) is not stored twice.

## Publish to IIS (server)

1. On the server install the **ASP.NET Core 8 Hosting Bundle** and restart IIS (`iisreset`).
2. In VS: right-click **Titanium.Converter.Web** → *Publish* → *Folder* → e.g. `publish\`
   (or `dotnet publish src/Titanium.Converter.Web -c Release -o publish`).
3. Copy `publish\` to e.g. `C:\inetpub\TitaniumConverter`.
4. IIS Manager → *Add Website* (or an application under the existing site), application pool
   **No Managed Code**. Enable *Windows Authentication* (and disable Anonymous) for the site.
5. Give the application pool identity (`IIS AppPool\<pool>`):
   * modify rights on `App_Data` and `converted` in the site folder;
   * a SQL login with `db_datareader`, `db_datawriter` and `EXECUTE` on PBI_Projects
     (`CREATE LOGIN [IIS AppPool\<pool>] FROM WINDOWS; ...`).
6. The included `web.config` sets `ASPNETCORE_ENVIRONMENT=Production` (server folder policy,
   Windows sign-in, `.\SQLEXPRESS1`). Check `appsettings.Production.json` for the instance name.
7. Browse to the site and open `/health` → `{"status":"ok"}`.

## How a conversion works

1. **Source** and **template** uploads are stored under random tokens in `App_Data/uploads`
   (older than 24 h are removed at start-up). A request can only name such a token, never a path.
2. `MappingSuggester` proposes a rule per template column: same name → source column; date/time split;
   `Timestamp (UTC)` → epoch from date + time + time zone; Network Id → SensorID; a single text value
   → fixed; values per SensorID learnt from the template's own rows; outside temperature from a
   template sheet with a day and a temperature column.
3. `DbMappingEnricher` fills blanks from the history database (per SensorID details, outside
   temperature from `ta.OutsideTemperature` when the template has no weather sheet).
4. `RuleFactory` turns each rule into an `IColumnRule` (Strategy); `ConversionEngine` runs them row by row
   and counts filled / missing values per column.
5. `ExcelWorkbookWriter` writes the template layout (header, units row, date/time formats, the
   template's other sheets) to a `.part` file and renames it, so a half-written file is never left behind.
