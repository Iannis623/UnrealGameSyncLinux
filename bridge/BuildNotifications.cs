using UnrealGameSync;

namespace KubuntuUgs;

internal sealed partial class BridgeSession
{
    object BuildNotifications()
    {
        List<object> notifications = new();
        if (!DeploymentSettings.Instance.EnableAlerts || perforce == null || events == null) return notifications;
        if (ProjectValues("BuildHealthProject").Count > 0 || ProjectValues("DefaultIssueFilter").Count > 0) return notifications;
        HashSet<string> content = perforce.LatestProjectConfigFile.GetValues("Notifications.ContentBadges", Array.Empty<string>()).ToHashSet();
        Dictionary<string, BadgeData> latest = new(), success = new();
        foreach (int number in perforce.GetChanges().Select(change => change.Number).OrderByDescending(number => number))
        foreach (BadgeData badge in events.GetSummaryForChange(number)?.Badges ?? new())
        {
            if (badge.Result is BadgeResult.Success or BadgeResult.Warning or BadgeResult.Failure) latest.TryAdd(badge.BuildType, badge);
            if (badge.Result == BadgeResult.Success) success.TryAdd(badge.BuildType, badge);
        }
        foreach (BadgeData badge in latest.Values.OrderBy(badge => badge.BuildType))
        {
            if (badge.Result is not (BadgeResult.Warning or BadgeResult.Failure)) continue;
            int own = content.Contains(badge.BuildType) ? perforce.LastChangeByCurrentUser : perforce.LastCodeChangeByCurrentUser;
            if (own > 0 && badge.ChangeNumber >= own && (!success.TryGetValue(badge.BuildType, out BadgeData? good) || good.ChangeNumber < own)) notifications.Add(new { type = badge.BuildType, change = own, message = $"CIS {badge.Result} after your last submitted changelist ({own}).", url = badge.Url });
        }
        return notifications;
    }
}
