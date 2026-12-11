using System.Text;
using System.Text.Json;
using EpicGames.Core;
using EpicGames.Horde;
using EpicGames.Perforce;
using Microsoft.Extensions.DependencyInjection;
using UnrealGameSync;

namespace KubuntuUgs;

internal sealed partial class BridgeSession
{
    Task<List<BaseArchiveChannel>> EnumerateArchivesAsync(CancellationToken cancellation) => BaseArchive.EnumerateChannelsAsync(Context.PerforceClient!, provider!.GetService<IHordeClient>(), provider!.GetService<ICloudStorage>(), perforce!.LatestProjectConfigFile, Context.ProjectInfo!.ProjectIdentifier, BaseArchive.DefaultArchiveSources, cancellation);

    object ArchiveDtos() => channels.Select(channel => new { channel.Name, channel.Type, channel.ToolTip, channel.IgnoreRequiredBadges, revisions = channel.ChangeNumberToArchive.Select(pair => new { change = pair.Key, key = pair.Value.Key }) }).ToArray();

    string? ArchivesUnavailableReason()
    {
        if (Context.UserProjectSettings.ArchivesDeactivated) return "Archives are disabled in project settings.";
        if (Context.ProjectInfo!.IsUEFNProject && !Context.UserWorkspaceSettings!.SyncBaseContent) return "Enable Sync UEFN base content to use precompiled binaries.";
        return channels.Any(channel => channel.HasAny()) ? null : "No precompiled archives are available for this project.";
    }

    string ArchiveChangeOverride() => perforce!.LatestProjectConfigFile.FindSection(Context.ProjectInfo!.ProjectIdentifier)?.GetValue("ArchivesChangeListOverride", "")?.Trim() ?? "";

    async Task SelectArchivesAsync(JsonElement request, WorkspaceUpdateContext update, CancellationToken cancellation)
    {
        if (Context.UserProjectSettings!.ArchivesDeactivated) throw new ArchiveUnavailableException("Archives are disabled in project settings. Turn off Precompiled binaries to sync from source.");
        channels = await EnumerateArchivesAsync(cancellation);
        if (ArchivesUnavailableReason() is { } unavailable) throw new ArchiveUnavailableException(unavailable + " Turn off Precompiled binaries to sync from source.");
        string[] selected = Strings(request, "archiveChannels");
        if (selected.Length == 0) selected = SelectedChannels().Select(channel => channel.Name).ToArray();
        if (selected.Length == 0) throw new InvalidOperationException("Choose at least one configured archive channel; no archive is assumed automatically.");
        int archiveChange = update.ChangeNumber;
        string changeOverride = ArchiveChangeOverride();
        if (changeOverride.Length > 0) archiveChange = await ArchiveOverrideFactory.Create(changeOverride, Context.PerforceClient!.Settings, Log).GetChangelistAsync(archiveChange);
        HashSet<string> types = new(StringComparer.Ordinal);
        foreach (string type in channels.Select(channel => channel.Type).Concat(Context.WorkspaceState!.Current.ExpandedArchiveTypes).Distinct()) update.ArchiveTypeToArchive[type] = null;
        List<BaseArchiveChannel> selectedChannels = selected.Select(name => channels.FirstOrDefault(channel => channel.Name == name) ?? throw new InvalidOperationException($"Archive channel not found: {name}")).ToList();
        foreach (string name in selected)
        {
            BaseArchiveChannel channel = channels.FirstOrDefault(channel => channel.Name == name) ?? throw new InvalidOperationException($"Archive channel not found: {name}");
            if (!types.Add(channel.Type)) throw new InvalidOperationException($"Choose only one archive channel of type {channel.Type}.");
            IArchive? archive = changeOverride.Length > 0 ? channel.TryGetArchiveForChangeNumber(archiveChange, archiveChange) : ArchiveForChange(channel, update.ChangeNumber);
            if (archive == null) throw new ArchiveUnavailableException(MissingArchiveMessage(channel.Name, update.ChangeNumber));
            update.ArchiveTypeToArchive[channel.Type] = archive;
            if (channel.Type == IArchiveChannel.EditorArchiveType) update.Options &= ~(WorkspaceUpdateOptions.Build | WorkspaceUpdateOptions.GenerateProjectFiles | WorkspaceUpdateOptions.OpenSolutionAfterSync);
        }
        if (selectedChannels.Count == 1 && !selectedChannels[0].IgnoreRequiredBadges && !CumulativeBadgesPass(update.ChangeNumber, ProjectRequiredBadges())) throw new InvalidOperationException("This changelist has not passed the project's required badges.");
        update.Options |= WorkspaceUpdateOptions.SyncArchives;
        List<string> filters = new();
        ConfigUtils.GetProjectSettings(perforce!.LatestProjectConfigFile, Context.ProjectInfo!.ProjectIdentifier, "ZippedBinariesSyncFilter", filters);
        update.SyncFilter.AddRange(filters);
    }

    // Same code-boundary traversal as WorkspaceControl.GetArchiveForChangeNumberUncached.
    static string MissingArchiveMessage(string name, int change) =>
        $"No compatible {name} binaries are available for CL {change}. To sync this changelist from source, turn off Precompiled binaries.";

    IArchive? ArchiveForChange(BaseArchiveChannel channel, int change, List<int>? history = null)
        => FindArchiveForChange(channel, change, history ?? perforce!.GetChanges().Select(record => record.Number).Order().ToList(), IsContentOnlyChange);

    bool IsContentOnlyChange(int change) => perforce!.TryGetChangeDetails(change, out PerforceChangeDetails? details) && !details.ContainsCode;

    internal static IArchive? FindArchiveForChange(BaseArchiveChannel channel, int change, List<int> numbers, Func<int, bool> isContentOnly)
    {
        if (!channel.HasAny()) return null;
        int index = numbers.BinarySearch(change);
        if (index < 0) return null;
        while (index > 0 && isContentOnly(numbers[index])) index--;
        while (index < numbers.Count)
        {
            IArchive? archive = channel.TryGetArchiveForChangeNumber(numbers[index], change);
            if (archive != null) return archive;
            index++;
            if (index >= numbers.Count || !isContentOnly(numbers[index])) return null;
        }
        return null;
    }

    List<LatestChangeType> LatestTypes()
    {
        List<LatestChangeType> types = new() { LatestChangeType.LatestChange(), LatestChangeType.LatestGoodChange(), LatestChangeType.LatestStarredChange() };
        ConfigFile config = perforce!.LatestProjectConfigFile;
        List<string> definitions = config.GetValues("Sync.LatestChangeType", Array.Empty<string>()).ToList();
        ConfigUtils.GetProjectSettings(config, Context.ProjectInfo!.ProjectIdentifier, "LatestChangeType", definitions);
        foreach (string definition in definitions.Distinct()) if (LatestChangeType.TryParseConfigEntry(definition, out LatestChangeType? type)) types.Add(type);
        return types.OrderBy(type => type.OrderIndex).ToList();
    }

    static bool RequiredBadgesPass(IEnumerable<string> required, EventSummary? summary) => required.All(name => summary != null && summary.Badges.Any(badge => badge.BadgeName == name && badge.IsSuccess));

    internal static List<BaseArchiveChannel> ChannelsByPreference(IEnumerable<BaseArchiveChannel> available, IEnumerable<ArchiveSettings> settings)
    {
        Dictionary<string, (BaseArchiveChannel channel, int preference)> selected = new();
        foreach (BaseArchiveChannel channel in available)
        {
            ArchiveSettings? setting = settings.FirstOrDefault(value => value.Type == channel.Type);
            if (setting == null || !setting.Enabled) continue;
            int preference = setting.Order.IndexOf(channel.Name);
            if (preference < 0) preference = setting.Order.Count;
            if (!selected.TryGetValue(channel.Type, out var previous) || previous.preference > preference) selected[channel.Type] = (channel, preference);
        }
        return selected.Values.Select(value => value.channel).ToList();
    }

    List<BaseArchiveChannel> SelectedChannels()
    {
        if (archiveChannelNames.Length > 0)
            return archiveChannelNames.Select(name => channels.FirstOrDefault(channel => channel.Name == name)).OfType<BaseArchiveChannel>().ToList();
        List<BaseArchiveChannel> project = ChannelsByPreference(channels, Context.UserProjectSettings.Archives);
        return project.Count > 0 ? project : ChannelsByPreference(channels, DesktopSettings.Archives);
    }

    List<string> ProjectRequiredBadges()
    {
        List<string> values = new();
        ConfigUtils.GetProjectSettings(perforce!.LatestProjectConfigFile, Context.ProjectInfo.ProjectIdentifier, "RequiredBadges", values);
        if (values.Count == 0) values.AddRange(Context.UserProjectSettings.RequiredBadges);
        return values.SelectMany(value => value.Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)).Distinct().ToList();
    }

    bool CumulativeBadgesPass(int change, List<string> required)
    {
        if (required.Count == 0) return true;
        List<int> numbers = perforce!.GetChanges().Select(record => record.Number).Order().ToList();
        int index = numbers.BinarySearch(change);
        if (index < 0) return false;
        Dictionary<string, bool?> before = required.ToDictionary(name => name, _ => (bool?)null);
        Dictionary<string, bool?> after = required.ToDictionary(name => name, _ => (bool?)null);
        void Apply(int number, Dictionary<string, bool?> results)
        {
            EventSummary? summary = events!.GetSummaryForChange(number);
            if (summary == null) return;
            foreach (BadgeData badge in summary.Badges)
                if (results.TryGetValue(badge.BadgeName, out bool? prior) && !prior.HasValue) results[badge.BadgeName] = badge.IsSuccess;
        }
        for (int i = index; i >= 0 && before.Values.Any(value => !value.HasValue); i--) Apply(numbers[i], before);
        for (int i = index; i < numbers.Count && after.Values.Any(value => !value.HasValue); i++) Apply(numbers[i], after);
        return required.All(name => before[name] == true && after[name] == true);
    }

    async Task<int> ResolveLatestAsync(string name, JsonElement request, CancellationToken cancellation)
    {
        LatestChangeType type = LatestTypes().FirstOrDefault(type => type.Name == name) ?? throw new InvalidOperationException("Unknown latest-change selector.");
        if (!String.IsNullOrEmpty(type.ReadFrom))
        {
            PerforceResponse<PrintRecord<byte[]>> response = await Context.PerforceClient!.TryPrintDataAsync(type.ReadFrom, cancellation);
            response.EnsureSuccess();
            return Int32.Parse(Encoding.UTF8.GetString(response.Data.Contents ?? Array.Empty<byte>()).Trim());
        }
        events!.ApplyUpdates();
        List<int> sorted = perforce!.GetChanges().Select(change => change.Number).Order().ToList();
        HashSet<int> visible = request.TryGetProperty("visibleChanges", out JsonElement visibleElements) ? visibleElements.EnumerateArray().Select(value => value.GetInt32()).ToHashSet() : sorted.ToHashSet();
        List<BaseArchiveChannel> selectedChannels = Flag(request, "binaries") && !Context.UserProjectSettings.ArchivesDeactivated ? SelectedChannels() : new();
        bool Eligible(int number) => selectedChannels.All(channel => ArchiveForChange(channel, number, sorted) != null) && (selectedChannels.Count != 1 || selectedChannels[0].IgnoreRequiredBadges || CumulativeBadgesPass(number, ProjectRequiredBadges()));
        HashSet<int> promoted = perforce.GetPromotedChangeNumbers();
        foreach (int change in sorted.AsEnumerable().Reverse())
        {
            if (!visible.Contains(change) || !Eligible(change)) continue;
            EventSummary? summary = events.GetSummaryForChange(change);
            if (type.Good && summary?.Verdict != ReviewVerdict.Good) continue;
            if (type.Starred && summary?.LastStarReview?.Type != EventType.Starred && !promoted.Contains(change)) continue;
            if (!RequiredBadgesPass(type.RequiredBadges, summary)) continue;
            int selected = change;
            if (type.FindNewestGoodContent)
            {
                foreach (int next in sorted.Where(number => number > change))
                {
                    if (!perforce.TryGetChangeDetails(next, out PerforceChangeDetails? details) || details.ContainsCode || events.GetSummaryForChange(next)?.Verdict == ReviewVerdict.Bad || !Eligible(next)) break;
                    selected = next;
                }
            }
            return selected;
        }
        throw new InvalidOperationException("No loaded changelist meets this selector. Check metadata/CI status or load more history.");
    }
}

internal sealed class ArchiveUnavailableException(string message) : InvalidOperationException(message);
