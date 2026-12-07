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
                List<StreamsRecord> streams = await p4.GetStreamsAsync(null, cancellation);
                return new { server = settings.ServerAndPort, user = settings.UserName, items = streams.Select(stream => new { name = stream.Stream, description = stream.Name, type = stream.Type.ToString() }) };
            case "projects":
                if (settings.ClientName.Length == 0) throw new InvalidOperationException("Choose a Perforce workspace first.");
                string branch = Text(request, "branch").Trim('/');
                string prefix = "//" + settings.ClientName + (branch.Length > 0 ? "/" + branch : "");
                string[] patterns = new[] { ".uproject", ".uprojectdirs", ".uefnproject" }.Select(extension => prefix + "/..." + extension).ToArray();
                PerforceResponseList<FilesRecord> files = await p4.TryFilesAsync(FilesOptions.None, 10000, patterns, cancellation);
                foreach (PerforceResponse<FilesRecord> file in files)
                    if (!file.Succeeded && file.Error?.Generic != PerforceGenericCode.Empty) throw new PerforceException(file.Error!);

                var depotFiles = files.Where(file => file.Succeeded && file.Data.Action is not (FileAction.Delete or FileAction.MoveDelete))
                    .Select(file => file.Data.DepotFile).Distinct(StringComparer.Ordinal);
                List<object> projects = new();
                foreach (string[] batch in depotFiles.Chunk(100))
                {
                    await foreach (WhereRecord mapping in p4.WhereAsync(batch, cancellation))
                        if (!mapping.Unmap && mapping.ClientFile.StartsWith(prefix + "/", StringComparison.OrdinalIgnoreCase))
                            projects.Add(new { name = mapping.ClientFile, localPath = mapping.Path, depotPath = mapping.DepotFile });
                }
                return new { server = settings.ServerAndPort, user = settings.UserName, items = projects };
            default: throw new InvalidOperationException("Unknown discovery type.");
        }
    }

    async Task<object> SwitchWorkspaceStreamAsync(JsonElement request, CancellationToken cancellation)
    {
        string target = Text(request, "stream");
        if (!target.StartsWith("//", StringComparison.Ordinal) || target[2..].IndexOf('/') < 1)
            throw new InvalidOperationException("Choose a valid Perforce stream.");

        using FileStream lease = new(Path.Combine(Context.UserWorkspaceSettings!.ConfigFile.Directory.FullName, "kubuntu-update.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        IPerforceConnection client = Context.PerforceClient!;
        List<OpenedRecord> openedFiles = await client.OpenedAsync(OpenedOptions.None, FileSpecList.Any, cancellation).ToListAsync(cancellation);
        string[] paths = openedFiles.Select(file => file.DepotFile).Distinct(StringComparer.Ordinal).Order(StringComparer.Ordinal).ToArray();
        if (paths.Length > 0 && !paths.SequenceEqual(Strings(request, "reviewedFiles"), StringComparer.Ordinal))
            return new { switched = false, openedFiles = paths };

        SwitchClientOptions options = paths.Length == 0 ? SwitchClientOptions.None : SwitchClientOptions.IgnoreOpenFiles;
        await client.SwitchClientToStreamAsync(target, options, cancellation);
        needsReopen = true;
        return new { switched = true };
    }
}
