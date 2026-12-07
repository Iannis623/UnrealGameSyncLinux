using System.Drawing;
using System.Text.Json;
using System.Text.RegularExpressions;
using EpicGames.Core;
using EpicGames.Horde;
using EpicGames.Perforce;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using UnrealGameSync;

namespace KubuntuUgs;

internal sealed partial class BridgeSession
{
    internal static string? ReadStatusPanelMessage(ConfigFile config, string projectIdentifier)
    {
        if (ConfigUtils.TryGetProjectSetting(config, projectIdentifier, "CloudArchivesProjectOverride", out string? archiveProject)
            && !String.IsNullOrWhiteSpace(archiveProject)
            && ConfigUtils.TryGetProjectSetting(config, archiveProject, "Message", out string? archiveMessage)
            && !String.IsNullOrWhiteSpace(archiveMessage))
        {
            return archiveMessage;
        }

        return ConfigUtils.TryGetProjectSetting(config, projectIdentifier, "Message", out string? message)
            && !String.IsNullOrWhiteSpace(message) ? message : null;
    }

    internal static (string? Light, string? Dark) ReadStatusPanelColors(ConfigFile config, string projectIdentifier)
    {
        if (!ConfigUtils.TryGetProjectSetting(config, projectIdentifier, "StatusPanelColor", out string? setting))
            return (null, null);

        Color color;
        try { color = ColorTranslator.FromHtml(setting.Trim()); }
        catch (ArgumentException) { return (null, null); }
        if (color.IsEmpty || color.A == 0) return (null, null);

        static string ToHex(Color value) => $"#{value.R:X2}{value.G:X2}{value.B:X2}";
        return (ToHex(color), ToHex(ApplicationTheme.InvertColorBrightness(color)));
    }

    object HeaderActions(ConfigFile config, string project, IReadOnlyList<BuildStep> steps)
    {
        IHordeClient? horde = provider?.GetService<IHordeClient>();
        bool hasSetting(string name) => ConfigUtils.TryGetProjectSetting(config, project, name, out _);
        ConfigUtils.TryGetProjectSetting(config, project, "ServiceBadges", out string? serviceBadges);
        var badges = (serviceBadges ?? "").Split('\n', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries)
            .Select(name => events != null && events.TryGetLatestBadge(name, out BadgeData? badge)
                ? new { name, url = badge.Url, result = badge.Result.ToString() }
                : new { name, url = (string?)null, result = "Skipped" });
        IReadOnlyList<ToolInfo> enabledTools = tools?.GetEnabledTools() ?? Array.Empty<ToolInfo>();
        return new
        {
            streams = opened?.WorkspaceProjectStreamFilter,
            hordeUrl = horde?.ServerUrl.ToString(),
            hordeConnected = horde?.HasValidAccessToken() == true,
            sdkInfo = hasSetting("SdkInfo"),
            buildHealth = hasSetting("BuildHealthProject") || hasSetting("DefaultIssueFilter"),
            editorArchive = UsingEditorArchive(),
            badges,
            tools = enabledTools.SelectMany(tool => tool.Settings.StatusPanelLinks.Select(link => new
            {
                name = tool.Name,
                label = link.Label,
                safeWhenBusy = tool.Settings.SafeWhenBusy,
                plan = tool.Settings.SafeWhenBusy && tools!.GetToolPath(tool.Name) is DirectoryReference path ? BuildToolLinkPlan(link, path) : null
            })),
            steps = steps.Where(step => !String.IsNullOrWhiteSpace(step.StatusPanelLink) && (step.ToolId == Guid.Empty || enabledTools.Any(tool => tool.Id == step.ToolId)))
                .Select(step => new { id = step.UniqueId, label = step.StatusPanelLink })
        };
    }

    async Task<object> HeaderChangeAsync(JsonElement request, CancellationToken cancellation)
    {
        int number = Int(request, "change", 0);
        if (number <= 0) throw new InvalidOperationException("Choose a valid changelist.");
        List<ChangesRecord> records = await Context.PerforceClient!.GetChangesAsync(
            ChangesOptions.LongOutput, 1, ChangeStatus.Submitted, $"//...@{number},{number}", cancellation);
        ChangesRecord record = records.SingleOrDefault() ?? throw new InvalidOperationException($"Changelist {number} was not found.");
        return new { number = record.Number, user = record.User, description = record.Description };
    }

    List<string> ProjectValues(string key)
    {
        List<string> values = new();
        ConfigUtils.GetProjectSettings(perforce!.LatestProjectConfigFile, Context.ProjectInfo.ProjectIdentifier, key, values);
        return values;
    }

    List<LockableEditorArgument> EditorRules()
    {
        List<LockableEditorArgument> rules = DesktopSettings.EditorArguments.Select(value => new LockableEditorArgument(value)).ToList();
        foreach (string argument in editorArguments)
            if (!rules.Any(rule => rule.Name == argument)) rules.Add(new LockableEditorArgument(argument, true));
        foreach (string definition in ProjectValues("DefaultEditorArgument").Distinct())
        {
            if (!LockableEditorArgument.TryParseConfigEntry(definition, out LockableEditorArgument? rule)) continue;
            int index = rules.FindIndex(value => value.Name == rule.Name);
            if (index < 0) rules.Add(rule);
            else if (rule.Locked) rules[index] = rule;
        }
        return rules;
    }

    object DescriptionLinks(int change, string description)
    {
        List<object> links = new();
        foreach (string definition in perforce!.LatestProjectConfigFile.GetValues("Badges.DescriptionBadges", Array.Empty<string>()).Distinct())
        {
            ConfigObject config = new(definition);
            string pattern = config.GetValue("Pattern", "");
            string name = config.GetValue("Name", "");
            if (pattern.Length == 0 || name.Length == 0) continue;
            Match[] matches;
            try { matches = Regex.Matches(description, pattern, RegexOptions.Multiline, TimeSpan.FromMilliseconds(250)).Cast<Match>().ToArray(); }
            catch (Exception error) when (error is ArgumentException or RegexMatchTimeoutException) { Log.LogWarning("Invalid description badge {Name}: {Message}", name, error.Message); continue; }
            foreach (Match match in matches)
            {
                string Expand(string key, string fallback = "")
                {
                    string text = config.GetValue(key, fallback);
                    for (int index = 1; index < match.Groups.Count; index++) text = text.Replace("$" + index, match.Groups[index].Value, StringComparison.Ordinal);
                    return text;
                }
                string captured = Expand("MultiCaptureGroup");
                string[] captures = captured.Length == 0 ? new[] { "" } : captured.Split(config.GetValue("SubGroupSplit", ","));
                foreach (string capture in captures)
                {
                    string url = Expand("Url");
                    string label = Expand("Name"), arguments = Expand("Arguments");
                    if (captured.Length > 0) { url = url.Replace("$*", capture.Trim(), StringComparison.OrdinalIgnoreCase); label = label.Replace("$*", capture.Trim(), StringComparison.OrdinalIgnoreCase); arguments = arguments.Replace("$*", capture.Trim(), StringComparison.OrdinalIgnoreCase); }
                    links.Add(new { name = label, url, arguments, group = Expand("Group"), color = config.GetValue("Color", "#909090") });
                }
                if (config.GetValue("SingleMatch", false)) break;
            }
        }
        string swarm = ProjectValues("SwarmURL").LastOrDefault() ?? "";
        if (swarm.Length > 0) links.Add(new { name = "View in Swarm", url = swarm.TrimEnd('/') + "/changes/" + change, arguments = "", group = "Review", color = "#909090" });
        string horde = Text(connection, "hordeUrl").TrimEnd('/');
        if (horde.Length > 0)
        {
            string[] tags = ProjectValues("PreflightTag").SelectMany(value => value.Split(',', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries)).ToArray();
            foreach (string line in description.Split('\n'))
            foreach (string tag in tags)
            {
                if (!line.StartsWith(tag + " ", StringComparison.OrdinalIgnoreCase)) continue;
                string id = line[(tag.Length + 1)..].Trim().Replace(horde + "/job/", "", StringComparison.OrdinalIgnoreCase);
                if (id.Equals("none", StringComparison.OrdinalIgnoreCase) || id.Equals("skip", StringComparison.OrdinalIgnoreCase)) continue;
                links.Add(new { name = "Preflight " + id, url = horde + "/job/" + id, arguments = "", group = "Preflight", color = "#909090" });
            }
        }
        return links;
    }

    async Task<object> HordeLoginAsync(CancellationToken cancellation)
    {
        IHordeClient horde = provider!.GetService<IHordeClient>() ?? throw new InvalidOperationException("Configure a Horde URL for this project first.");
        bool authenticated = await horde.LoginAsync(true, cancellation);
        if (!authenticated) throw new InvalidOperationException("Horde authentication did not complete.");
        perforce!.Refresh();
        return new { authenticated = true };
    }
}
