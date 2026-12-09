// Original host code. Linked Epic sources retain their original copyright/license.
using System.Collections.Concurrent;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace KubuntuUgs;

internal static class BridgeHost
{
    internal static readonly JsonSerializerOptions Json = new()
    {
        PropertyNameCaseInsensitive = true,
        IncludeFields = true,
        Converters = { new JsonStringEnumConverter() }
    };
    static readonly object OutputLock = new();
    static readonly object CancellationLock = new();
    internal static CancellationTokenSource? ActiveCancellation;
    internal static string? ActiveId;

    public static int Main(string[] args)
    {
        if (args.SequenceEqual(new[] { "--self-test" })) return BridgeTests.Run();
        if (args.FirstOrDefault() == "--cli") return RunCli(args.Skip(1).ToArray());
        using Pump pump = new();
        Task server = pump.RunAsync(async () =>
        {
            await using BridgeSession session = new();
            using BlockingCollection<JsonElement> requests = new(64);
            Task reader = Task.Run(async () =>
            {
                try
                {
                    while (await Console.In.ReadLineAsync() is string input)
                    {
                        if (input.Length > 4 * 1024 * 1024) throw new InvalidOperationException("Request exceeds 4 MiB.");
                        using JsonDocument document = JsonDocument.Parse(input);
                        JsonElement request = document.RootElement.Clone();
                        string operation = request.GetProperty("operation").GetString() ?? "";
                        if (operation == "cancel") { CancelActive(); continue; }
                        if (!requests.TryAdd(request)) Emit("error", new { message = "Request queue is full." }, request.GetProperty("id").GetString());
                    }
                }
                catch (Exception error) { Emit("fatal", new { message = error.Message }); }
                finally { CancelActive(); requests.CompleteAdding(); }
            });
            while (true)
            {
                JsonElement? next = await Task.Run(() => requests.TryTake(out JsonElement item, Timeout.Infinite) ? (JsonElement?)item : null);
                if (next == null) break;
                JsonElement request = next.Value;
                ActiveId = request.TryGetProperty("id", out JsonElement id) ? id.GetString() : "";
                using CancellationTokenSource cancellation = new();
                lock (CancellationLock) ActiveCancellation = cancellation;
                try
                {
                    object? result = await session.ExecuteAsync(request, cancellation.Token);
                    Emit("result", result ?? new { }, ActiveId);
                }
                catch (OperationCanceledException) { Emit("cancelled", new { message = "Operation cancelled; files already changed remain changed." }, ActiveId); }
                catch (PerforceLoginRequiredException error) { Emit("error", new { message = error.Message, type = nameof(PerforceLoginRequiredException), server = error.Server, user = error.User }, ActiveId); }
                catch (Exception error) { Emit("error", new { message = error.Message, type = error.GetType().Name }, ActiveId); }
                finally { lock (CancellationLock) ActiveCancellation = null; ActiveId = null; }
            }
            await reader;
        });
        try { server.GetAwaiter().GetResult(); return 0; }
        catch (Exception error) { Emit("fatal", new { message = error.Message }); return 1; }
    }

    internal static void Emit(string kind, object? value, string? id = null)
    {
        lock (OutputLock)
        {
            Console.WriteLine("@ugs-json " + JsonSerializer.Serialize(new { kind, id, value }, Json));
            Console.Out.Flush();
        }
    }

    static void CancelActive() { lock (CancellationLock) ActiveCancellation?.Cancel(); }

    static int RunCli(string[] args)
    {
        try
        {
            using FileStream? lease = AcquireCliLease(args);
            using IDisposable settings = BridgeSession.AcquireCliSettingsLease(args, lease);
            return UnrealGameSyncCmd.Program.Main(args).GetAwaiter().GetResult();
        }
        catch (IOException error) { Console.Error.WriteLine("Could not acquire the Kubuntu UGS workspace lock: " + error.Message); return 1; }
    }

    internal static FileStream? AcquireCliLease(string[] args)
    {
        if (!new[] { "init", "switch", "config", "filter", "sync", "build" }.Contains(args.FirstOrDefault(), StringComparer.OrdinalIgnoreCase)) return null;
        for (DirectoryInfo? folder = new(Environment.CurrentDirectory); folder != null; folder = folder.Parent)
        {
            string metadata = Path.Combine(folder.FullName, ".ugs");
            if (File.Exists(Path.Combine(metadata, "settings.json"))) return new FileStream(Path.Combine(metadata, "kubuntu-update.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        }
        return null;
    }
}

// Epic monitors and state callbacks expect a serialized SynchronizationContext.
// This stays independent of Qt and alive during awaited update operations.
internal sealed class Pump : SynchronizationContext, IDisposable
{
    readonly BlockingCollection<(SendOrPostCallback, object?)> queue = new();
    readonly Thread thread;
    public Pump()
    {
        thread = new Thread(() =>
        {
            SetSynchronizationContext(this);
            foreach ((SendOrPostCallback callback, object? state) in queue.GetConsumingEnumerable())
            {
                try { callback(state); }
                catch (Exception error) { BridgeHost.Emit("error", new { message = error.Message }); }
            }
        }) { IsBackground = true, Name = "UGS domain context" };
        thread.Start();
    }
    public override void Post(SendOrPostCallback callback, object? state)
    {
        if (!queue.IsAddingCompleted) queue.TryAdd((callback, state));
    }
    public Task RunAsync(Func<Task> function)
    {
        TaskCompletionSource completion = new(TaskCreationOptions.RunContinuationsAsynchronously);
        Post(async _ => { try { await function(); completion.SetResult(); } catch (Exception error) { completion.SetException(error); } }, null);
        return completion.Task;
    }
    public void Dispose() { queue.CompleteAdding(); thread.Join(); queue.Dispose(); }
}
