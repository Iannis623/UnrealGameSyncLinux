using System.Text.Json;
using EpicGames.Perforce;
using Microsoft.Extensions.Logging.Abstractions;

namespace KubuntuUgs;

internal sealed partial class BridgeSession
{
    static async Task<object> DiscoverAsync(JsonElement request, CancellationToken cancellation)
    {
        PerforceSettings settings = new(PerforceSettings.Default);
        if (Text(request, "server").Length > 0) settings.ServerAndPort = Text(request, "server");
        if (Text(request, "user").Length > 0) settings.UserName = Text(request, "user");
        settings.ClientName = Text(request, "client", settings.ClientName ?? "");
        using IPerforceConnection p4 = await PerforceConnection.CreateAsync(settings, NullLogger.Instance);
        switch (Text(request, "kind", "clients"))
        {
            case "clients":
                InfoRecord info = await p4.GetInfoAsync(InfoOptions.ShortOutput, cancellation);
                List<ClientsRecord> clients = await p4.GetClientsAsync(ClientsOptions.None, null, 10000, null, settings.UserName, cancellation);
                return new { server = settings.ServerAndPort, user = settings.UserName, items = clients.Where(client => String.IsNullOrEmpty(client.Host) || String.Equals(client.Host, info.ClientHost, StringComparison.OrdinalIgnoreCase)).Select(client => new { name = client.Name, root = client.Root, stream = client.Stream, description = client.Description }) };
            case "streams":
                List<StreamsRecord> streams = await p4.GetStreamsAsync("//...", 10000, null, false, cancellation);
                return new { server = settings.ServerAndPort, user = settings.UserName, items = streams.Select(stream => new { name = stream.Stream, description = stream.Name, type = stream.Type.ToString() }) };
            case "projects":
                if (settings.ClientName.Length == 0) throw new InvalidOperationException("Choose a Perforce workspace first.");
                string prefix = "//" + settings.ClientName;
                List<FilesRecord> files = new();
                foreach (string extension in new[] { ".uproject", ".uprojectdirs", ".uefnproject" })
                {
                    PerforceResponseList<FilesRecord> response = await p4.TryFilesAsync(FilesOptions.None, 10000, prefix + "/..." + extension, cancellation);
                    if (response.Succeeded) files.AddRange(response.Data);
                    else foreach (PerforceResponse<FilesRecord> item in response) if (!item.Succeeded && item.Error?.Generic != PerforceGenericCode.Empty) throw new PerforceException(item.Error!);
                }
                List<object> projects = new();
                foreach (FilesRecord file in files)
                {
                    if (file.Action is FileAction.Delete or FileAction.MoveDelete) continue;
                    List<WhereRecord> mappings = await p4.WhereAsync(file.DepotFile, cancellation).Where(mapping => !mapping.Unmap).ToListAsync(cancellation);
                    foreach (WhereRecord mapping in mappings) projects.Add(new { name = mapping.ClientFile, localPath = mapping.Path, depotPath = file.DepotFile });
                }
                return new { server = settings.ServerAndPort, user = settings.UserName, items = projects };
            default: throw new InvalidOperationException("Unknown discovery type.");
        }
    }
}
