using System.Text.Json;
using EpicGames.Perforce;
using Microsoft.Extensions.Logging.Abstractions;

namespace KubuntuUgs;

internal sealed partial class BridgeSession
{
    static async Task<object> PerforceLoginAsync(JsonElement request, CancellationToken cancellation)
    {
        PerforceSettings settings = new(PerforceSettings.Default);
        if (Text(request, "server").Length > 0) settings.ServerAndPort = Text(request, "server");
        if (Text(request, "user").Length > 0) settings.UserName = Text(request, "user");
        // Credentials travel only over the private process pipe, never argv, desktop
        // settings, diagnostics, or logs. The native Perforce client owns the ticket.
        using IPerforceConnection connection = await PerforceConnection.CreateAsync(settings, NullLogger.Instance);
        await connection.LoginAsync(Text(request, "password"), cancellation);
        return new { authenticated = true };
    }
}
