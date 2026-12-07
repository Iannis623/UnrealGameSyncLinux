using System.Text.Json;

namespace KubuntuUgs;

internal enum CleanupPreset { Defaults, Missing, Empty, All, None }

internal sealed class CleanupNode(string id, FileSystemInfo file, CleanupNode? parent = null, string? action = null, bool byDefault = false)
{
    internal string Id { get; } = id;
    internal FileSystemInfo File { get; } = file;
    internal CleanupNode? Parent { get; } = parent;
    internal string? Action { get; } = action;
    internal bool ByDefault { get; } = byDefault;
    internal bool Existing { get; } = file.Exists;
    internal (long Length, long Modified) Fingerprint { get; } = file is FileInfo info && info.Exists ? (info.Length, info.LastWriteTimeUtc.Ticks) : (0, 0);
    internal List<CleanupNode>? Children { get; set; }
    internal bool Prunable { get; set; }
    internal int Total { get; private set; }
    internal int Selected { get; private set; }

    internal void Initialize()
    {
        if (Children == null)
        {
            Total = 1;
            Selected = ByDefault ? 1 : 0;
            return;
        }
        Children.Sort((left, right) => StringComparer.OrdinalIgnoreCase.Compare(left.File.Name, right.File.Name));
        foreach (CleanupNode node in Children)
        {
            node.Initialize();
            Total += node.Total;
            Selected += node.Selected;
        }
    }

    internal void Apply(CleanupPreset preset)
    {
        if (Children != null)
        {
            Selected = 0;
            foreach (CleanupNode child in Children)
            {
                child.Apply(preset);
                Selected += child.Selected;
            }
            return;
        }
        Selected = (preset switch
        {
            CleanupPreset.Defaults => ByDefault,
            CleanupPreset.Missing => Action == "sync" && !Existing,
            CleanupPreset.Empty => Action == "emptyDirectory",
            CleanupPreset.All => true,
            _ => false,
        }) ? 1 : 0;
    }

    internal IEnumerable<CleanupNode> Toggle(bool check)
    {
        int previous = Selected;
        Apply(check ? CleanupPreset.All : CleanupPreset.None);
        int delta = Selected - previous;
        for (CleanupNode? ancestor = Parent; ancestor != null; ancestor = ancestor.Parent)
        {
            ancestor.Selected += delta;
            yield return ancestor;
        }
    }

    internal IEnumerable<CleanupNode> SelectedNodes()
    {
        if (Selected == 0) yield break;
        if (Children != null)
        {
            foreach (CleanupNode child in Children)
            foreach (CleanupNode selected in child.SelectedNodes())
                yield return selected;

            if (Prunable && Selected == Total) yield return this;
        }
        else yield return this;
    }

    internal object Page(int offset)
    {
        const int pageSize = 100;
        IReadOnlyList<CleanupNode> children = Children ?? [];
        if (offset < 0 || offset > children.Count) throw new InvalidOperationException("Invalid cleanup preview offset.");
        return new
        {
            entries = children.Skip(offset).Take(pageSize).Select(node => new
            {
                id = node.Id, name = node.File.Name, action = node.Action ?? (node.Prunable ? "pruneDirectory" : "folder"),
                existing = node.Existing, expandable = node.Children?.Count > 0, selected = node.Selected, total = node.Total,
            }),
            next = offset + pageSize < children.Count ? offset + pageSize : (int?)null,
        };
    }
}

internal sealed partial class BridgeSession
{
    CleanupNode? cleanTree;
    readonly Dictionary<string, CleanupNode> cleanNodes = new(StringComparer.Ordinal);
    string cleanToken = "";

    void ClearCleanPreview()
    {
        cleanNodes.Clear();
        cleanTree = null;
        cleanToken = "";
    }

    CleanupNode CheckedCleanTree(JsonElement request)
    {
        if (cleanTree == null || Text(request, "token") != cleanToken) throw new InvalidOperationException("Cleanup preview expired. Scan again.");
        return cleanTree;
    }

    CleanupNode GetCleanupNode(string id) => cleanNodes.GetValueOrDefault(id) ?? throw new InvalidOperationException("Unknown cleanup candidate.");

    object CleanPage(JsonElement request)
    {
        _ = CheckedCleanTree(request);
        return GetCleanupNode(Text(request, "node")).Page(Int(request, "offset", 0));
    }

    object CleanSelect(JsonElement request)
    {
        CleanupNode tree = CheckedCleanTree(request);
        string requested = Text(request, "preset");
        if (requested.Length > 0)
        {
            if (!Enum.TryParse(requested, ignoreCase: true, out CleanupPreset preset) || !Enum.IsDefined(preset))
                throw new InvalidOperationException("Unknown cleanup preset.");
            tree.Apply(preset);
            return new { selected = tree.Selected, page = tree.Page(0) };
        }

        CleanupNode node = GetCleanupNode(Text(request, "node"));
        var updates = node.Toggle(Flag(request, "checked")).Select(ancestor => new { id = ancestor.Id, selected = ancestor.Selected }).ToArray();
        return new { selected = tree.Selected, updates };
    }
}
