// Optional MSBuild task for the closed, plain [Fact] subset of xUnit v2.
// Examine ECMA-335 metadata only. Never load a test assembly or invoke test code.
using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Reflection.Metadata;
using System.Reflection.PortableExecutable;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Build.Framework;

namespace Chimera
{
    public sealed class FactIndex : ITask
    {
        [Required] public string AssemblyPath { get; set; }
        [Required] public string IndexPath { get; set; }
        [Output] public string Receipt { get; private set; } = "unsupported";
        public IBuildEngine BuildEngine { get; set; }
        public ITaskHost HostObject { get; set; }

        private const int MaxCases = 8192;
        private const int MaxAssemblyBytes = 32 * 1024 * 1024;
        private const int MaxIndexBytes = 512 * 1024;

        // Reject inherited tests, custom discovery and ambiguous names. An
        // unsupported assembly simply has no index and takes ordinary VSTest.
        private static bool OrdinaryName(string name)
        {
            if (name.Length == 0 || name.Length > 512) return false;
            bool start = true;
            foreach (char c in name)
            {
                if (c == '.')
                {
                    if (start) return false;
                    start = true;
                    continue;
                }
                if (c != '_' && !char.IsAsciiLetter(c) && (start || !char.IsAsciiDigit(c))) return false;
                start = false;
            }
            return !start;
        }

        private static bool External(MetadataReader md, EntityHandle handle,
                                     out string assembly, out string ns, out string name)
        {
            assembly = ns = name = "";
            if (handle.Kind != HandleKind.TypeReference) return false;
            var type = md.GetTypeReference((TypeReferenceHandle)handle);
            if (type.ResolutionScope.Kind != HandleKind.AssemblyReference) return false;
            var origin = md.GetAssemblyReference((AssemblyReferenceHandle)type.ResolutionScope);
            assembly = md.GetString(origin.Name);
            ns = md.GetString(type.Namespace);
            name = md.GetString(type.Name);
            return true;
        }

        private static bool Inspect(MetadataReader md, SortedSet<string> facts)
        {
            if (!md.IsAssembly || md.MethodDefinitions.Count > 65536) return false;
            // Assembly-level custom frameworks and discovery policies may
            // change membership even if every method has an ordinary Fact.
            foreach (var id in md.GetAssemblyDefinition().GetCustomAttributes())
            {
                var attribute = md.GetCustomAttribute(id);
                if (attribute.Constructor.Kind != HandleKind.MemberReference) return false;
                var member = md.GetMemberReference((MemberReferenceHandle)attribute.Constructor);
                if (!External(md, member.Parent, out var origin, out var space, out _)
                    || origin != "System.Runtime"
                    || (space != "System" && !space.StartsWith("System.", StringComparison.Ordinal)))
                    return false;
            }
            foreach (var typeId in md.TypeDefinitions)
            {
                var type = md.GetTypeDefinition(typeId);
                bool visible = (type.Attributes & TypeAttributes.VisibilityMask) == TypeAttributes.Public;
                if (type.IsNested && (type.Attributes & TypeAttributes.VisibilityMask) == TypeAttributes.NestedPublic)
                    return false;
                if (visible && (!External(md, type.BaseType, out var parent, out var ns, out var baseName)
                    || parent != "System.Runtime" || ns != "System" || baseName != "Object"))
                    return false;
                foreach (var methodId in type.GetMethods())
                {
                    var method = md.GetMethodDefinition(methodId);
                    bool marked = false;
                    foreach (var attributeId in method.GetCustomAttributes())
                    {
                        var attribute = md.GetCustomAttribute(attributeId);
                        if (attribute.Constructor.Kind != HandleKind.MemberReference) return false;
                        var member = md.GetMemberReference((MemberReferenceHandle)attribute.Constructor);
                        if (!External(md, member.Parent, out var origin, out var space, out var name)) return false;
                        if (origin == "System.Runtime" && (space == "System" || space.StartsWith("System.", StringComparison.Ordinal)))
                            continue;
                        if (origin != "xunit.core" || space != "Xunit" || name != "FactAttribute"
                            || md.GetString(member.Name) != ".ctor" || marked) return false;
                        // Plain parameterless constructor and zero named arguments.
                        // Skip, custom display names, timeouts and theories use VSTest.
                        var encoded = md.GetBlobReader(attribute.Value);
                        if (encoded.Length != 4 || encoded.ReadUInt16() != 1 || encoded.ReadUInt16() != 0)
                            return false;
                        marked = true;
                    }
                    if (!marked) continue;
                    if (!visible || (type.Attributes & TypeAttributes.Abstract) != 0
                        || type.GetGenericParameters().Count != 0 || method.GetGenericParameters().Count != 0
                        || (method.Attributes & MethodAttributes.MemberAccessMask) != MethodAttributes.Public
                        || (method.Attributes & (MethodAttributes.Abstract | MethodAttributes.SpecialName)) != 0)
                        return false;
                    var signature = md.GetBlobReader(method.Signature);
                    var header = signature.ReadSignatureHeader();
                    if (header.Kind != SignatureKind.Method || header.IsGeneric || signature.ReadCompressedInteger() != 0)
                        return false;
                    string owner = md.GetString(type.Name);
                    string scope = md.GetString(type.Namespace);
                    if (scope.Length != 0) owner = scope + "." + owner;
                    string id = owner + "." + md.GetString(method.Name);
                    if (!OrdinaryName(id) || facts.Count >= MaxCases || !facts.Add(id)) return false;
                }
            }
            return facts.Count > 0;
        }

        public bool Execute()
        {
            try
            {
                using var stream = File.Open(AssemblyPath, FileMode.Open, FileAccess.Read, FileShare.Read);
                if (stream.Length <= 0 || stream.Length > MaxAssemblyBytes) return true;
                using var pe = new PEReader(stream, PEStreamOptions.LeaveOpen);
                var facts = new SortedSet<string>(StringComparer.Ordinal);
                if (!pe.HasMetadata || !Inspect(pe.GetMetadataReader(), facts)) return true;

                stream.Position = 0;
                string digest = Convert.ToHexString(SHA256.HashData(stream)).ToLowerInvariant();
                string text = "CHIMERA-FACTS-1\t" + digest + "\t" + facts.Count + "\n"
                            + string.Join("\n", facts) + "\n";
                if (text.Length > MaxIndexBytes) return true;
                byte[] bytes = Encoding.ASCII.GetBytes(text);
                using var file = new FileStream(IndexPath, FileMode.CreateNew, FileAccess.Write, FileShare.None);
                file.Write(bytes);
                Receipt = Convert.ToHexString(SHA256.HashData(bytes)).ToLowerInvariant();
                return true;
            }
            catch (BadImageFormatException)
            {
                return true;
            }
        }
    }
}
