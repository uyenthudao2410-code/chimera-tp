// One process, one assembly, one run. The installed xUnit adapter owns
// discovery and execution. Microsoft's TRX logger owns the report.
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.Loader;
using Microsoft.VisualStudio.TestPlatform.ObjectModel;
using Microsoft.VisualStudio.TestPlatform.ObjectModel.Adapter;
using Microsoft.VisualStudio.TestPlatform.ObjectModel.Client;
using Microsoft.VisualStudio.TestPlatform.ObjectModel.Logging;

internal static class Entry
{
    static int Main(string[] args)
    {
        try
        {
            if (args.Length != 3) throw new ArgumentException("expected assembly, SDK and results directory");
            var assembly = Path.GetFullPath(args[0]);
            var sdk = Path.GetFullPath(args[1]);
            var folder = Path.GetFullPath(args[2]);
            var output = Path.GetDirectoryName(assembly);
            Directory.SetCurrentDirectory(output);
            AppContext.SetData("APP_CONTEXT_BASE_DIRECTORY", output + Path.DirectorySeparatorChar);

            // Use the same object model as the SDK's logger. Other application
            // assemblies belong to this test's isolated output directory.
            AssemblyLoadContext.Default.Resolving += (context, name) =>
            {
                var id = name.Name;
                if (id.EndsWith(".resources", StringComparison.OrdinalIgnoreCase)) return null;
                var platform = id.StartsWith("Microsoft.TestPlatform.", StringComparison.Ordinal)
                            || id.StartsWith("Microsoft.VisualStudio.TestPlatform.", StringComparison.Ordinal);
                var file = Path.Combine(platform ? sdk : output, id + ".dll");
                return File.Exists(file) ? context.LoadFromAssemblyPath(file) : null;
            };
            return Execute(assembly, sdk, folder);
        }
        catch (Exception e)
        {
            Console.Error.WriteLine(e);
            return 2;
        }
    }

    // Install assembly resolution before the JIT binds VSTest types.
    [MethodImpl(MethodImplOptions.NoInlining)]
    private static int Execute(string assembly, string sdk, string folder)
        => new IsolatedRun(assembly, folder).Execute(sdk);
}

internal sealed class LogEvents : TestLoggerEvents
{
#pragma warning disable CS0067
    public override event EventHandler<TestRunMessageEventArgs> TestRunMessage;
    public override event EventHandler<TestRunStartEventArgs> TestRunStart;
    public override event EventHandler<TestResultEventArgs> TestResult;
    public override event EventHandler<TestRunCompleteEventArgs> TestRunComplete;
    public override event EventHandler<DiscoveryStartEventArgs> DiscoveryStart;
    public override event EventHandler<TestRunMessageEventArgs> DiscoveryMessage;
    public override event EventHandler<DiscoveredTestsEventArgs> DiscoveredTests;
    public override event EventHandler<DiscoveryCompleteEventArgs> DiscoveryComplete;
#pragma warning restore CS0067

    public void Record(TestResult result) => TestResult(this, new TestResultEventArgs(result));

    public void Complete(TimeSpan elapsed)
    {
        var done = new TestRunCompleteEventArgs(null, false, false, null, new Collection<AttachmentSet>(), elapsed);
        TestRunComplete(this, done);
    }
}

internal sealed class IsolatedRun : IFrameworkHandle, IRunContext, IRunSettings, ITestCaseDiscoverySink
{
    private readonly string assembly;
    private readonly object sync = new();
    private readonly LogEvents logger = new();
    private readonly Dictionary<Guid, TestCase> cases = new();
    private readonly HashSet<Guid> started = new();
    private readonly Dictionary<Guid, TestOutcome> ended = new();
    private readonly Dictionary<Guid, TestOutcome> outcomes = new();
    private bool invalid;
    private int failureMessages;
    private int skipMessages;

    public IsolatedRun(string target, string folder)
    {
        assembly = target;
        TestRunDirectory = folder;
    }

    public bool EnableShutdownAfterTestRun { get; set; }
    public bool InIsolation => true;
    public bool KeepAlive => false;
    public bool IsDataCollectionEnabled => false;
    public bool IsBeingDebugged => false;
    public string TestRunDirectory { get; }
    public string SolutionDirectory => null;
    public IRunSettings RunSettings => this;
    public string SettingsXml => "<RunSettings></RunSettings>";
    public ISettingsProvider GetSettings(string name) => null;
    public ITestCaseFilterExpression GetTestCaseFilter(
        IEnumerable<string> properties, Func<string, TestProperty> provider) => null;

    public int LaunchProcessWithDebuggerAttached(
        string file, string dir, string args, IDictionary<string, string> env)
        => throw new NotSupportedException("debugger requested");
    public void RecordAttachments(IList<AttachmentSet> attachments)
        => throw new NotSupportedException("attachments requested");

    public void SendMessage(TestMessageLevel level, string message)
    {
        if (level == TestMessageLevel.Informational) return;
        lock (sync)
        {
            // xUnit 3.1.4 reports assertion failures and declared skips on
            // the diagnostic channel as well as through RecordResult.
            if (message.StartsWith("[xUnit.net ", StringComparison.Ordinal)
                && level == TestMessageLevel.Error && message.EndsWith(" [FAIL]", StringComparison.Ordinal))
                failureMessages++;
            else if (message.StartsWith("[xUnit.net ", StringComparison.Ordinal)
                && level == TestMessageLevel.Warning && message.EndsWith(" [SKIP]", StringComparison.Ordinal))
                skipMessages++;
            else
                invalid = true;
            Console.Error.WriteLine(message);
        }
    }

    private void Require(bool condition)
    {
        if (condition) return;
        invalid = true;
        throw new InvalidDataException("inconsistent test adapter events");
    }

    private Guid Identity(TestCase test)
    {
        Require(test.Id != Guid.Empty && StringComparer.OrdinalIgnoreCase.Equals(test.Source, assembly));
        return test.Id;
    }

    public void SendTestCase(TestCase test)
    {
        lock (sync) Require(cases.Count < 8192 && cases.TryAdd(Identity(test), test));
    }

    public void RecordStart(TestCase test)
    {
        lock (sync)
        {
            var id = Identity(test);
            Require(cases.ContainsKey(id) && started.Add(id));
        }
    }

    public void RecordEnd(TestCase test, TestOutcome outcome)
    {
        lock (sync)
        {
            var id = Identity(test);
            Require(started.Contains(id) && ended.TryAdd(id, outcome));
        }
    }

    public void RecordResult(TestResult result)
    {
        lock (sync)
        {
            var id = Identity(result.TestCase);
            Require(started.Contains(id) && outcomes.TryAdd(id, result.Outcome));
            Require(result.Outcome is TestOutcome.Passed or TestOutcome.Failed or TestOutcome.Skipped);
            if (result.Outcome == TestOutcome.Failed)
            {
                Console.Error.WriteLine(result.TestCase.FullyQualifiedName);
                Console.Error.WriteLine(result.ErrorMessage);
                Console.Error.WriteLine(result.ErrorStackTrace);
            }
            logger.Record(result);
        }
    }

    public int Execute(string sdk)
    {
        var timer = Stopwatch.StartNew();
        var extension = Path.Combine(sdk, "Extensions",
            "Microsoft.VisualStudio.TestPlatform.Extensions.Trx.TestLogger.dll");
        var loggerType = Assembly.LoadFrom(extension).GetType(
            "Microsoft.VisualStudio.TestPlatform.Extensions.TrxLogger.TrxLogger", true);
        ((ITestLogger)Activator.CreateInstance(loggerType)).Initialize(logger, TestRunDirectory);

        var file = Path.Combine(Path.GetDirectoryName(assembly), "xunit.runner.visualstudio.testadapter.dll");
        var adapter = Assembly.LoadFrom(file).GetType("Xunit.Runner.VisualStudio.VsTestRunner", true);
        var runner = Activator.CreateInstance(adapter);
        ((ITestDiscoverer)runner).DiscoverTests(new[] { assembly }, this, this, this);
        Require(!invalid && cases.Count > 0);
        ((ITestExecutor)runner).RunTests(cases.Values.ToArray(), this, this);

        lock (sync)
        {
            Require(!invalid && started.SetEquals(cases.Keys));
            Require(started.SetEquals(ended.Keys) && started.SetEquals(outcomes.Keys));
            Require(ended.All(pair => outcomes[pair.Key] == pair.Value));
            Require(failureMessages == outcomes.Values.Count(outcome => outcome == TestOutcome.Failed));
            Require(skipMessages == outcomes.Values.Count(outcome => outcome == TestOutcome.Skipped));
            logger.Complete(timer.Elapsed);

            // This event ledger is independent from TRX serialization. The
            // parent compares both against the original VSTest inventory.
            var path = Path.Combine(TestRunDirectory, "adapter.events");
            using var stream = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None);
            using var writer = new StreamWriter(stream);
            foreach (var pair in outcomes) writer.WriteLine($"{pair.Key:D}\t{pair.Value}");
            Console.WriteLine($"Chimera adapter complete {Environment.ProcessId} {cases.Count}");
            return outcomes.ContainsValue(TestOutcome.Failed) ? 1 : 0;
        }
    }
}
