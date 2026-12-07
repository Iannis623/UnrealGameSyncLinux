using System.Text.Json;
using System.Text.RegularExpressions;
using EpicGames.Core;
using Microsoft.Extensions.Logging;
using UnrealGameSync;

namespace KubuntuUgs;

internal sealed partial class BridgeSession
{
    internal static IssueAlertReason CalculateIssueAlert(IssueData issue, string user, bool show, int unassigned, int unacknowledged, int unresolved)
    {
        IssueAlertReason reason = 0;
        if (issue.FixChange != 0 || issue.ResolvedAt.HasValue) return reason;
        TimeSpan age = issue.RetrievedAt - issue.CreatedAt;
        if (issue.Owner == null)
        {
            if (issue.Notify) reason |= IssueAlertReason.Normal;
            if (show && unassigned >= 0 && age >= TimeSpan.FromMinutes(unassigned)) reason |= IssueAlertReason.UnassignedTimer;
        }
        else if (!issue.AcknowledgedAt.HasValue)
        {
            if (String.Equals(issue.Owner, user, StringComparison.OrdinalIgnoreCase)) reason |= IssueAlertReason.Owner;
            else if (show && unacknowledged >= 0 && age >= TimeSpan.FromMinutes(unacknowledged)) reason |= IssueAlertReason.UnacknowledgedTimer;
        }
        if (show && unresolved >= 0 && age >= TimeSpan.FromMinutes(unresolved)) reason |= IssueAlertReason.UnresolvedTimer;
        return reason;
    }

    object IssueAlerts()
    {
        if (issues == null || !DeploymentSettings.Instance.EnableAlerts) return Array.Empty<object>();
        return issues.GetIssues().Select(issue =>
        {
            bool show = DesktopSettings.NotifyProjects.Count == 0 || issue.Projects.Any(project => DesktopSettings.NotifyProjects.Contains(project, StringComparer.OrdinalIgnoreCase));
            IssueAlertReason reason = CalculateIssueAlert(issue, issues.UserName, show, DesktopSettings.NotifyUnassignedMinutes, DesktopSettings.NotifyUnacknowledgedMinutes, DesktopSettings.NotifyUnresolvedMinutes);
            return new { issue, reason = (int)reason, user = issues.UserName };
        }).Where(alert => alert.reason != 0).ToArray();
    }

    async Task<object> IssuesAsync(JsonElement request, CancellationToken cancellation)
    {
        if (issues?.ApiUrl == null) throw new InvalidOperationException("No build-issue service is configured for this project.");
        long id = request.TryGetProperty("issue", out JsonElement number) ? number.GetInt64() : 0;
        if (request.TryGetProperty("update", out JsonElement fields))
        {
            if (id <= 0) throw new InvalidOperationException("Choose an issue first.");
            IssueUpdateData update = new() { Id = id, Owner = fields.TryGetProperty("Owner", out _) ? Text(fields, "Owner") : null! };
            if (fields.TryGetProperty("NominatedBy", out _)) update.NominatedBy = Text(fields, "NominatedBy");
            if (fields.TryGetProperty("Acknowledged", out _)) update.Acknowledged = Flag(fields, "Acknowledged");
            if (fields.TryGetProperty("Resolved", out _)) update.Resolved = Flag(fields, "Resolved");
            if (fields.TryGetProperty("FixChange", out _)) { update.FixChange = Int(fields, "FixChange"); if (update.FixChange < -1) throw new InvalidOperationException("Fix changelist must be -1 (systemic), 0 (unfixed), or a submitted change."); }
            issues.PostUpdate(update);
            return new { queued = true, status = issues.LastStatusMessage };
        }
        if (id > 0)
        {
            string url = issues.ApiUrl + "/api/issues/" + id;
            IssueData issue = await RestApi.GetAsync<IssueData>(url, cancellation);
            List<IssueBuildData> builds = await RestApi.GetAsync<List<IssueBuildData>>(url + "/builds", cancellation);
            List<IssueDiagnosticData> diagnostics = await RestApi.GetAsync<List<IssueDiagnosticData>>(url + "/diagnostics", cancellation);
            return new { issue, builds, diagnostics };
        }
        int count = Math.Clamp(Int(request, "count", 100), 1, 10000);
        List<IssueData> rows = await RestApi.GetAsync<List<IssueData>>(issues.ApiUrl + (Flag(request, "resolved") ? $"/api/issues?includeresolved=true&maxresults={count}" : "/api/issues"), cancellation);
        Dictionary<string, Regex> filters = new();
        foreach (string definition in ProjectValues("IssueFilters"))
        {
            ConfigObject config = new(definition);
            string name = config.GetValue("Name", ""), pattern = config.GetValue("Pattern", "");
            if (name.Length == 0 || pattern.Length == 0) continue;
            string stream = Context.ProjectInfo.StreamName ?? "";
            string depot = stream.Split('/', StringSplitOptions.RemoveEmptyEntries).FirstOrDefault() ?? "";
            try { filters[name] = new Regex("^(?:" + pattern.Replace("$(Depot)", depot, StringComparison.OrdinalIgnoreCase).Replace("$(Stream)", stream, StringComparison.OrdinalIgnoreCase) + ")$", RegexOptions.IgnoreCase, TimeSpan.FromMilliseconds(250)); }
            catch (ArgumentException error) { Log.LogWarning("Ignoring issue filter {Name}: {Message}", name, error.Message); }
        }
        string health = ProjectValues("BuildHealthProject").LastOrDefault() ?? "";
        string selected = Text(request, "filter", health.Length > 0 ? health : ProjectValues("DefaultIssueFilter").LastOrDefault() ?? "");
        if (selected == health && health.Length > 0) rows = rows.Where(issue => issue.Project.Equals(health, StringComparison.OrdinalIgnoreCase)).ToList();
        else if (filters.TryGetValue(selected, out Regex? pattern))
        {
            try { rows = rows.Where(issue => issue.Streams.Any(pattern.IsMatch)).ToList(); }
            catch (RegexMatchTimeoutException error) { Log.LogWarning("Ignoring timed-out issue filter {Name}: {Message}", selected, error.Message); filters.Remove(selected); selected = ""; }
        }
        return new { issues = rows, filters = filters.Keys.Concat(health.Length > 0 ? new[] { health } : Array.Empty<string>()).Distinct(), filter = selected, user = issues.UserName, status = issues.LastStatusMessage, pending = issues.HasPendingUpdate() };
    }

    async Task<object> RunToolAsync(JsonElement request, CancellationToken cancellation)
    {
        using FileStream lease = ToolsLease();
        await tools!.GetDataFromBackendAsync();
        string name = Text(request, "name");
        DirectoryReference directory = tools.GetToolPath(name) ?? throw new InvalidOperationException("Install the configured tool before running it.");
        string command = Text(request, "command"); int space = command.IndexOf(' ');
        string executable = space < 0 ? command : command[..space];
        if (executable.Length == 0) throw new InvalidOperationException("The tool command is empty.");
        cancellation.ThrowIfCancellationRequested();
        // Preserve the source tool-command split; the Qt adapter owns detached
        // desktop process lifetime, like editor and status-panel tool launches.
        return new { name, program = FileReference.Combine(directory, executable).FullName, arguments = space < 0 ? "" : command[(space + 1)..], directory = directory.FullName };
    }
}
