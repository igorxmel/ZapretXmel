using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Reflection;
using Microsoft.Win32;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.ServiceProcess;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Win32.SafeHandles;

internal sealed class StatusPipe : IDisposable
{
    internal const string ServiceName = "ZapretXmelStatusPrototype";
    internal const string ServicePipe = "ZapretXmel.Status.v1";
    internal const byte QueryStatus = 1;

    private const byte StartCore = 2, StopCore = 3, QueryControl = 4;
    internal enum Reply : byte
    {
        Unsupported, NotInstalled, Running, Stopped, Transitioning, Unknown,
        Accepted, Denied,
    }

    private readonly bool control;

    private readonly NamedPipeServerStream pipe;
    private readonly CancellationTokenSource stop = new CancellationTokenSource();
    private readonly Task worker;

    internal StatusPipe(string name, SecurityIdentifier client, bool control = false)
    {
        this.control = control;
        var security = new PipeSecurity();
        security.SetAccessRuleProtection(true, false);
        security.AddAccessRule(new PipeAccessRule(
            new SecurityIdentifier(WellKnownSidType.NetworkSid, null),
            PipeAccessRights.FullControl, AccessControlType.Deny));
        security.AddAccessRule(new PipeAccessRule(
            new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null),
            PipeAccessRights.FullControl, AccessControlType.Allow));
        security.AddAccessRule(new PipeAccessRule(
            client, PipeAccessRights.ReadWrite | PipeAccessRights.Synchronize, AccessControlType.Allow));

        // One instance in .NET Framework uses FILE_FLAG_FIRST_PIPE_INSTANCE.
        pipe = new NamedPipeServerStream(name, PipeDirection.InOut, 1, PipeTransmissionMode.Byte,
            PipeOptions.Asynchronous, 64, 64, security);
        worker = Serve(stop.Token);
    }

    private async Task Serve(CancellationToken token)
    {
        try
        {
            while (!token.IsCancellationRequested)
            {
                await pipe.WaitForConnectionAsync(token).ConfigureAwait(false);
                try
                {
                    int request = await ReadByte(pipe, token).ConfigureAwait(false);
                    if (request >= 0)
                    {
                        byte reply = (byte)Dispatch(request);
                        await pipe.WriteAsync(new[] { reply }, 0, 1, token).ConfigureAwait(false);
                        // Let the client read the reply before Disconnect discards buffered data.
                        await ReadByte(pipe, token).ConfigureAwait(false);
                    }
                }
                catch (IOException)
                {
                    // A client can disappear at any point in the exchange.
                }
                finally
                {
                    pipe.Disconnect();
                }
            }
        }
        catch (OperationCanceledException)
        {
            if (!token.IsCancellationRequested)
                throw;
        }
    }

    private Reply Dispatch(int request)
    {
        if (request == QueryStatus)
            return ReadCoreStatus();
        if (request != StartCore && request != StopCore && request != QueryControl)
            return Reply.Unsupported;
        if (!control || !StatusPrototype.CanControlCore())
            return Reply.Denied;
        if (request == QueryControl)
            return Reply.Accepted;

        return StatusPrototype.SwitchCore(request == StartCore) ? Reply.Accepted : Reply.Denied;
    }

    private static Reply ReadCoreStatus()
    {
        using (var core = new ServiceController("zapret"))
        {
            try
            {
                switch (core.Status)
                {
                    case ServiceControllerStatus.Running: return Reply.Running;
                    case ServiceControllerStatus.Stopped: return Reply.Stopped;
                    case ServiceControllerStatus.StartPending:
                    case ServiceControllerStatus.StopPending: return Reply.Transitioning;
                    default: return Reply.Unknown;
                }
            }
            catch (InvalidOperationException failure)
            {
                var cause = failure.InnerException as Win32Exception;
                return cause != null && cause.NativeErrorCode == 1060 ? Reply.NotInstalled : Reply.Unknown;
            }
        }
    }

    [DllImport("kernel32.dll")]
    private static extern bool CancelIoEx(SafePipeHandle handle, IntPtr overlapped);

    internal static async Task<int> ReadByte(PipeStream stream, CancellationToken token)
    {
        var buffer = new byte[1];
        var read = stream.ReadAsync(buffer, 0, buffer.Length);
        using (var deadline = CancellationTokenSource.CreateLinkedTokenSource(token))
        using (deadline.Token.Register(() => CancelIoEx(stream.SafePipeHandle, IntPtr.Zero)))
        {
            deadline.CancelAfter(2000);
            try
            {
                return await read.ConfigureAwait(false) == 1 ? buffer[0] : -1;
            }
            catch (IOException)
            {
                if (!deadline.IsCancellationRequested)
                    throw;
                return -1;
            }
            catch (OperationCanceledException)
            {
                if (!deadline.IsCancellationRequested)
                    throw;
                return -1;
            }
        }
    }

    public void Dispose()
    {
        stop.Cancel();
        try
        {
            worker.GetAwaiter().GetResult();
        }
        finally
        {
            pipe.Dispose();
            stop.Dispose();
        }
    }
}

internal sealed class StatusService : ServiceBase
{
    private readonly SecurityIdentifier client;
    private StatusPipe host;

    internal StatusService(SecurityIdentifier client)
    {
        ServiceName = StatusPipe.ServiceName;
        this.client = client;
    }

    protected override void OnStart(string[] args)
    {
        using (var identity = WindowsIdentity.GetCurrent())
            host = new StatusPipe(StatusPipe.ServicePipe, client,
                identity.User.IsWellKnown(WellKnownSidType.LocalServiceSid));
    }

    protected override void OnStop()
    {
        host.Dispose();
        host = null;
    }
}

internal static class StatusPrototype
{
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetNamedPipeServerProcessId(SafePipeHandle pipe, out uint pid);

    [StructLayout(LayoutKind.Sequential)]
    private struct ServiceStatusProcess
    {
        internal uint Type, State, Accepted, Win32Exit, ServiceExit, Checkpoint, WaitHint, Pid, Flags;
    }

    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr OpenSCManager(string machine, string database, uint access);

    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr OpenService(IntPtr manager, string name, uint access);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool QueryServiceStatusEx(IntPtr service, int level,
        out ServiceStatusProcess status, int size, out int needed);

    [DllImport("advapi32.dll")]
    private static extern bool CloseServiceHandle(IntPtr handle);

    internal static bool CanControlCore()
    {
        if (!ProtectedCore.IsApproved())
            return false;
        IntPtr manager = OpenSCManager(null, null, 1);
        if (manager == IntPtr.Zero)
            return false;
        try
        {
            const uint queryStartStop = 0x34;
            IntPtr service = OpenService(manager, "zapret", queryStartStop);
            if (service == IntPtr.Zero)
                return false;
            CloseServiceHandle(service);
            return true;
        }
        finally { CloseServiceHandle(manager); }
    }

    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool StartService(IntPtr service, uint args, IntPtr values);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool ControlService(IntPtr service, uint control, out ServiceStatus status);

    [StructLayout(LayoutKind.Sequential)]
    private struct ServiceStatus
    {
        internal uint Type, State, Accepted, Win32Exit, ServiceExit, Checkpoint, WaitHint;
    }

    internal static bool SwitchCore(bool enable)
    {
        if (enable && !ProtectedCore.CanStart())
            return false;
        IntPtr manager = OpenSCManager(null, null, 1);
        if (manager == IntPtr.Zero)
            return false;
        try
        {
            IntPtr service = OpenService(manager, "zapret", enable ? 0x10u : 0x20u);
            if (service == IntPtr.Zero)
                return false;
            try
            {
                if (enable)
                    return StartService(service, 0, IntPtr.Zero) || Marshal.GetLastWin32Error() == 1056;
                ServiceStatus status;
                return ControlService(service, 1, out status) || Marshal.GetLastWin32Error() == 1062;
            }
            finally { CloseServiceHandle(service); }
        }
        finally { CloseServiceHandle(manager); }
    }

    private static uint StatusServicePid()
    {
        const uint connect = 1, queryStatus = 4, running = 4;
        IntPtr manager = OpenSCManager(null, null, connect);
        if (manager == IntPtr.Zero)
            throw new Win32Exception(Marshal.GetLastWin32Error(), "Cannot connect to SCM.");
        try
        {
            IntPtr service = OpenService(manager, StatusPipe.ServiceName, queryStatus);
            if (service == IntPtr.Zero)
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Cannot open the status service.");
            try
            {
                ServiceStatusProcess status;
                int needed;
                if (!QueryServiceStatusEx(service, 0, out status, Marshal.SizeOf(typeof(ServiceStatusProcess)),
                    out needed))
                    throw new Win32Exception(Marshal.GetLastWin32Error(), "Cannot query the status service.");
                if (status.State != running || status.Pid == 0)
                    throw new IOException("The status service is not running.");
                return status.Pid;
            }
            finally { CloseServiceHandle(service); }
        }
        finally { CloseServiceHandle(manager); }
    }

    private static StatusPipe.Reply Query(string pipeName, uint expectedPid)
    {
        using (var pipe = new NamedPipeClientStream(".", pipeName,
            PipeAccessRights.ReadWrite | PipeAccessRights.Synchronize, PipeOptions.Asynchronous,
            TokenImpersonationLevel.Identification, HandleInheritability.None))
        {
            pipe.Connect(2000);
            uint pid;
            if (!GetNamedPipeServerProcessId(pipe.SafePipeHandle, out pid) || pid != expectedPid)
                throw new IOException("Unexpected status pipe server.");
            pipe.WriteByte(StatusPipe.QueryStatus);
            int reply = StatusPipe.ReadByte(pipe, CancellationToken.None).GetAwaiter().GetResult();
            if (reply < (int)StatusPipe.Reply.NotInstalled || reply > (int)StatusPipe.Reply.Unknown)
                throw new IOException("Invalid or missing status reply.");
            return (StatusPipe.Reply)reply;
        }
    }

    private const string InstalledName = "ZapretXmelStatusService.exe";

    private static string InstalledPath()
    {
        return Path.Combine(Environment.SystemDirectory, InstalledName);
    }

    private static int Sc(string arguments)
    {
        var info = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "sc.exe"), arguments)
        {
            UseShellExecute = false,
            CreateNoWindow = true,
        };
        using (var process = Process.Start(info))
        {
            if (!process.WaitForExit(15000))
                throw new System.TimeoutException("SCM command timed out.");
            return process.ExitCode;
        }
    }

    private static bool OwnRegistration()
    {
        using (var key = Registry.LocalMachine.OpenSubKey(
            @"SYSTEM\CurrentControlSet\Services\" + StatusPipe.ServiceName))
        {
            if (key == null)
                return false;
            var image = key.GetValue("ImagePath") as string;
            if (image == null || !image.StartsWith("\"" + InstalledPath() + "\" --service ",
                StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("Unexpected status service registration.");
            return true;
        }
    }

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool QueryServiceObjectSecurity(IntPtr service, uint securityInformation,
        byte[] descriptor, uint length, out uint needed);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool SetServiceObjectSecurity(IntPtr service, uint securityInformation,
        byte[] descriptor);

    private static void GrantCoreControl()
    {
        const uint dacl = 4;
        const uint queryStartStop = 0x34;
        IntPtr manager = OpenSCManager(null, null, 1);
        if (manager == IntPtr.Zero)
            throw new Win32Exception(Marshal.GetLastWin32Error());
        try
        {
            IntPtr service = OpenService(manager, "zapret", 0x00060000);
            if (service == IntPtr.Zero)
                throw new Win32Exception(Marshal.GetLastWin32Error());
            try
            {
                uint needed;
                QueryServiceObjectSecurity(service, dacl, null, 0, out needed);
                if (needed == 0)
                    throw new Win32Exception(Marshal.GetLastWin32Error());
                byte[] buffer = new byte[needed];
                if (!QueryServiceObjectSecurity(service, dacl, buffer, needed, out needed))
                    throw new Win32Exception(Marshal.GetLastWin32Error());
                var descriptor = new RawSecurityDescriptor(buffer, 0);
                if (descriptor.DiscretionaryAcl == null)
                    throw new InvalidOperationException("The core service has no DACL.");
                var identity = (SecurityIdentifier)new NTAccount("NT SERVICE", StatusPipe.ServiceName)
                    .Translate(typeof(SecurityIdentifier));
                for (int i = 0; i < descriptor.DiscretionaryAcl.Count; i++)
                {
                    var existing = descriptor.DiscretionaryAcl[i] as CommonAce;
                    if (existing != null && existing.AceQualifier == AceQualifier.AccessAllowed &&
                        existing.SecurityIdentifier == identity && existing.AccessMask == queryStartStop)
                        return;
                }
                descriptor.DiscretionaryAcl.InsertAce(descriptor.DiscretionaryAcl.Count,
                    new CommonAce(AceFlags.None, AceQualifier.AccessAllowed, (int)queryStartStop,
                        identity, false, null));
                buffer = new byte[descriptor.BinaryLength];
                descriptor.GetBinaryForm(buffer, 0);
                if (!SetServiceObjectSecurity(service, dacl, buffer))
                    throw new Win32Exception(Marshal.GetLastWin32Error());
            }
            finally { CloseServiceHandle(service); }
        }
        finally { CloseServiceHandle(manager); }
    }

    private static void Maintain(string action)
    {
        if (!String.Equals(Assembly.GetExecutingAssembly().Location, InstalledPath(),
            StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("Service maintenance requires the installed binary.");

        bool exists = OwnRegistration();
        if (action == "--approve-core")
        {
            if (!exists)
                throw new InvalidOperationException("Install the status service first.");
            ProtectedCore.Approve(GrantCoreControl);
            return;
        }
        if (action == "--install")
        {
            if (!exists)
            {
                string sid;
                using (var user = WindowsIdentity.GetCurrent())
                    sid = user.User.Value;
                string image = "\\\"" + InstalledPath() + "\\\" --service " + sid;
                int rc = Sc("create " + StatusPipe.ServiceName + " binPath= \"" + image +
                    "\" start= auto obj= \"NT AUTHORITY\\LocalService\"");
                if (rc != 0)
                    throw new Win32Exception(rc);
                try { EnableServiceSidAndStart(); }
                catch
                {
                    Sc("delete " + StatusPipe.ServiceName);
                    throw;
                }
            }
            else
                EnableServiceSidAndStart();
            return;
        }

        if (!exists)
            return;
        using (var service = new ServiceController(StatusPipe.ServiceName))
        {
            if (service.Status != ServiceControllerStatus.Stopped)
            {
                if (service.Status != ServiceControllerStatus.StopPending)
                    service.Stop();
                service.WaitForStatus(ServiceControllerStatus.Stopped, TimeSpan.FromSeconds(15));
            }
        }
        if (action == "--remove")
        {
            int rc = Sc("delete " + StatusPipe.ServiceName);
            if (rc != 0 && rc != 1060)
                throw new Win32Exception(rc);
        }
    }

    private static void EnableServiceSidAndStart()
    {
        int rc = Sc("sidtype " + StatusPipe.ServiceName + " unrestricted");
        if (rc != 0)
            throw new Win32Exception(rc);
        using (var service = new ServiceController(StatusPipe.ServiceName))
        {
            if (service.Status == ServiceControllerStatus.Stopped)
                service.Start();
            service.WaitForStatus(ServiceControllerStatus.Running, TimeSpan.FromSeconds(15));
        }
    }

    private static int Main(string[] args)
    {
        try
        {
            if (args.Length == 1 && (args[0] == "--install" || args[0] == "--remove" ||
                args[0] == "--stop-installed" || args[0] == "--approve-core"))
            {
                Maintain(args[0]);
                return 0;
            }
            if (args.Length == 2 && args[0] == "--service")
            {
                ServiceBase.Run(new StatusService(new SecurityIdentifier(args[1])));
                return 0;
            }
            if (args.Length == 3 && args[0] == "--console")
            {
                using (new StatusPipe(args[1], new SecurityIdentifier(args[2])))
                {
                    Console.WriteLine("ready");
                    Console.ReadLine();
                }
                return 0;
            }
            if (args.Length == 1 && args[0] == "--status")
            {
                Console.WriteLine(Query(StatusPipe.ServicePipe, StatusServicePid()));
                return 0;
            }
            if (args.Length == 3 && args[0] == "--status")
            {
                Console.WriteLine(Query(args[1], uint.Parse(args[2])));
                return 0;
            }
            Console.Error.WriteLine("Use --console <pipe> <user-SID> or --status [<pipe> <server-PID>].");
            return 2;
        }
        catch (Win32Exception failure)
        {
            Console.Error.WriteLine("{0} Win32 error: {1}.", failure.Message, failure.NativeErrorCode);
            return 1;
        }
        catch (Exception failure)
        {
            Console.Error.WriteLine(failure.Message);
            return 1;
        }
    }
}
