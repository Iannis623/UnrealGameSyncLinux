using System.Text.Json;
using EpicGames.Core;
using EpicGames.Perforce;
using Microsoft.Extensions.Logging.Abstractions;
using UnrealGameSync;

namespace KubuntuUgs;

internal sealed class PerforceLoginRequiredException(IPerforceSettings settings)
    : Exception("Sign in to Perforce to continue.")
{
    public string Server { get; } = settings.ServerAndPort;
    public string User { get; } = settings.UserName;
}

internal sealed partial class BridgeSession
{
    static PerforceSettings RequestedPerforceSettings(JsonElement request)
    {
        PerforceSettings settings = PerforceSettings.FromDirectory(new DirectoryReference(Environment.CurrentDirectory));
        if (Text(request, "server").Length > 0) settings.ServerAndPort = Text(request, "server");
        if (Text(request, "user").Length > 0) settings.UserName = Text(request, "user");
        if (Text(request, "client").Length > 0) settings.ClientName = Text(request, "client");
        return settings;
    }

    static async Task RequirePerforceLoginAsync(IPerforceConnection perforce, CancellationToken cancellation)
    {
        PerforceResponse<LoginRecord> status = await perforce.TryGetLoginStateAsync(cancellation);
        if (status.Succeeded) return;
        // Perforce uses different generic codes for missing and expired tickets.
        // Match authentication messages so trust, transport and account errors stay visible.
        string message = status.Error?.Data ?? "";
        if (message.Contains("password (P4PASSWD) invalid or unset", StringComparison.OrdinalIgnoreCase)
            || message.Contains("session has expired", StringComparison.OrdinalIgnoreCase)
            || message.Contains("not logged in", StringComparison.OrdinalIgnoreCase)
            || message.Contains("please login", StringComparison.OrdinalIgnoreCase)
            || message.Contains("please log in", StringComparison.OrdinalIgnoreCase))
            throw new PerforceLoginRequiredException(perforce.Settings);
        status.EnsureSuccess();
    }

    async Task CheckMonitorLoginAsync(PerforceMonitor monitor, IPerforceSettings settings)
    {
        try
        {
            using IPerforceConnection perforce = await PerforceConnection.CreateAsync(settings, NullLogger.Instance);
            await RequirePerforceLoginAsync(perforce, CancellationToken.None);
        }
        catch (PerforceLoginRequiredException error)
        {
            if (perforce == monitor)
                BridgeHost.Emit("loginExpired", new { message = error.Message, server = error.Server, user = error.User });
        }
        catch (Exception error)
        {
            if (perforce == monitor) BridgeHost.Emit("monitorError", new { message = error.Message });
        }
    }

    static async Task<object> PerforceLoginAsync(JsonElement request, CancellationToken cancellation)
    {
        PerforceSettings settings = RequestedPerforceSettings(request);
        string password = Text(request, "password");
        if (password.Length == 0) throw new InvalidOperationException("Enter your Perforce password.");
        // Credentials travel only over the private process pipe, never argv, desktop
        // settings, diagnostics, or logs. The native Perforce client owns the ticket.
        try
        {
            using IPerforceConnection connection = await PerforceConnection.CreateAsync(settings, NullLogger.Instance);
            await connection.LoginAsync(password, cancellation);
        }
        catch (Exception error) when (error is not OperationCanceledException)
        {
            throw new InvalidOperationException(error.Message.Replace(password, "[redacted]", StringComparison.Ordinal));
        }
        return new { authenticated = true };
    }
}
