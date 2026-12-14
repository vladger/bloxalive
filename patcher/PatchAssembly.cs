using System;
using System.Collections.Generic;
using System.IO;
using Mono.Cecil;
using Mono.Cecil.Cil;

namespace PatchAssembly;

internal static class Program
{
    private static int Main(string[] args)
    {
        if (args.Length < 4)
        {
            Console.Error.WriteLine("Usage: PatchAssembly <input_dll> <output_dll> <host> <port> [http|https]");
            return 1;
        }

        string inputDll = args[0];
        string outputDll = args[1];
        string host = args[2].Trim();
        string port = args[3].Trim().TrimStart(':');
        string scheme = args.Length >= 5 ? args[4].Trim().ToLowerInvariant() : "http";

        if (scheme != "http" && scheme != "https")
        {
            Console.Error.WriteLine($"Unsupported scheme '{scheme}'. Use 'http' or 'https'.");
            return 1;
        }

        string httpPrefix = scheme + "://";
        string wsPrefix = (scheme == "https" ? "wss://" : "ws://");
        string portSuffix = ":" + port;
        string baseUrl = $"{httpPrefix}{host}{portSuffix}";

        var exactReplacements = new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["https://api.bloxelsbuilder.com:443/v2/accounts?exists="] = $"{baseUrl}/v2/accounts?exists=",
            ["http://api.bloxelsbuilder.com/api/fast-game/"] = $"{baseUrl}/api/fast-game/",
            ["http://bloxels-s3-sync.us-west-2.elasticbeanstalk.com/"] = $"{baseUrl}/s3-sync/",
            ["https://s3-us-west-2.amazonaws.com/"] = $"{baseUrl}/s3/",
            ["http://glu-brain-staging.ymczdksckx.us-west-2.elasticbeanstalk.com"] = $"{baseUrl}/glu",
            ["http://glu-brain-staging.ymczdksckx.us-west-2.elasticbeanstalk.com/builder/notification"] = $"{baseUrl}/glu/builder/notification",
            ["http://glu-brain-staging.ymczdksckx.us-west-2.elasticbeanstalk.com/builder/user"] = $"{baseUrl}/glu/builder/user",
        };

        var resolver = new DefaultAssemblyResolver();
        resolver.AddSearchDirectory(Path.GetDirectoryName(Path.GetFullPath(inputDll)) ?? ".");

        var readerParams = new ReaderParameters { AssemblyResolver = resolver, ReadWrite = false };
        using var assembly = AssemblyDefinition.ReadAssembly(inputDll, readerParams);

        int patchCount = 0;

        foreach (var module in assembly.Modules)
        {
            foreach (var type in module.GetTypes())
            {
                bool isServerInterface = type.Name == "BloxelServerInterface";

                foreach (var method in type.Methods)
                {
                    if (!method.HasBody)
                        continue;

                    foreach (var instr in method.Body.Instructions)
                    {
                        if (instr.OpCode != OpCodes.Ldstr || instr.Operand is not string s)
                            continue;

                        string? updated = null;

                        if (exactReplacements.TryGetValue(s, out var exact))
                        {
                            updated = exact;
                        }
                        else if (isServerInterface)
                        {
                            if (s == "https://") updated = httpPrefix;
                            else if (s == "wss://") updated = wsPrefix;
                            else if (s == "api.bloxelsbuilder.com" || s == "staging-lb.bloxelsbuilder.com") updated = host;
                            else if (s == ":443" || s == ":80") updated = portSuffix;
                        }
                        else if (s.Contains("api.bloxelsbuilder.com", StringComparison.Ordinal) ||
                                 s.Contains("staging-lb.bloxelsbuilder.com", StringComparison.Ordinal))
                        {
                            updated = s
                                .Replace("https://api.bloxelsbuilder.com:443", baseUrl, StringComparison.Ordinal)
                                .Replace("https://api.bloxelsbuilder.com", baseUrl, StringComparison.Ordinal)
                                .Replace("http://api.bloxelsbuilder.com", baseUrl, StringComparison.Ordinal)
                                .Replace("https://staging-lb.bloxelsbuilder.com:443", baseUrl, StringComparison.Ordinal)
                                .Replace("https://staging-lb.bloxelsbuilder.com", baseUrl, StringComparison.Ordinal);
                        }

                        if (updated != null && updated != s)
                        {
                            instr.Operand = updated;
                            patchCount++;
                            Console.WriteLine($"[Patch] {type.FullName}.{method.Name}: \"{s}\" -> \"{updated}\"");
                        }
                    }
                }
            }
        }

        if (patchCount == 0)
        {
            Console.Error.WriteLine("Warning: No matching server strings were patched. Is this the right Assembly-CSharp.dll?");
        }
        else
        {
            Console.WriteLine($"Successfully patched {patchCount} string reference(s) -> {baseUrl}");
        }

        string outDir = Path.GetDirectoryName(Path.GetFullPath(outputDll)) ?? ".";
        Directory.CreateDirectory(outDir);
        assembly.Write(outputDll);
        return 0;
    }
}
