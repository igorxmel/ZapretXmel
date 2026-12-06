using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Security;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text.RegularExpressions;
using Microsoft.Win32;

internal static class ProtectedCore
{
    private const string Services = @"SYSTEM\CurrentControlSet\Services\";
    private const string Approved = "ApprovedCoreImage";
    private static readonly SecurityIdentifier SystemSid =
        new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null);
    private static readonly SecurityIdentifier AdminSid =
        new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null);
    private static readonly SecurityIdentifier InstallerSid =
        new SecurityIdentifier("S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464");
    private static readonly HashSet<string> FileOptions = new HashSet<string>(StringComparer.Ordinal)
    {
        "hostlist", "hostlist-exclude", "ipset", "ipset-exclude",
    };
    private static readonly HashSet<string> ValueOptions = new HashSet<string>(StringComparer.Ordinal)
    {
        "filter-l7", "filter-tcp", "filter-udp", "hostlist-domains", "hostlist-exclude-domains",
        "import", "in-range", "ipcache-hostname", "ipcache-lifetime", "lua-desync", "name",
        "new", "out-range", "payload", "template", "wf-tcp-empty", "wf-tcp-out", "wf-udp-out",
    };
    private static readonly Regex PlainValue = new Regex(@"\A[a-zA-Z0-9_.,:!+*=/ -]*\z");
    private static readonly Regex HexBlob = new Regex(@"\A[a-zA-Z0-9_]+:0x[0-9a-fA-F]+\z");

    internal static bool IsApproved()
    {
        try
        {
            using (var helper = Registry.LocalMachine.OpenSubKey(Services + StatusPipe.ServiceName))
            {
                var image = helper == null ? null : helper.GetValue(Approved) as string;
                return image != null && String.Equals(image, CoreImage(), StringComparison.Ordinal);
            }
        }
        catch (UnauthorizedAccessException) { return false; }
        catch (SecurityException) { return false; }
        catch (IOException) { return false; }
    }

    internal static void Approve(Action grant)
    {
        using (var identity = WindowsIdentity.GetCurrent())
            if (!new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator))
                throw new UnauthorizedAccessException("Core approval requires an administrator.");

        using (var helper = Registry.LocalMachine.OpenSubKey(Services + StatusPipe.ServiceName, true))
        {
            if (helper == null)
                throw new InvalidOperationException("Install the status service first.");
            helper.DeleteValue(Approved, false);

            string image = CoreImage();
            ValidateStorage(image);
            grant();
            helper.SetValue(Approved, image, RegistryValueKind.String);
        }
    }

    internal static bool CanStart()
    {
        if (!IsApproved())
            return false;
        try
        {
            ValidateStorage(CoreImage());
            return true;
        }
        catch (UnauthorizedAccessException) { return false; }
        catch (InvalidOperationException) { return false; }
        catch (ArgumentException) { return false; }
        catch (SecurityException) { return false; }
        catch (IOException) { return false; }
        catch (Win32Exception) { return false; }
    }

    private static void ValidateStorage(string image)
    {
        string programFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        if (String.IsNullOrEmpty(programFiles))
            throw new InvalidOperationException("Cannot locate Program Files.");
        string root = Path.Combine(programFiles, "ZapretXmel");
        CheckEntry(new DirectoryInfo(programFiles));
        CheckEntry(new DirectoryInfo(root));
        CheckEntry(new FileInfo(Path.Combine(root, "protected-core.ini")));
        if (File.Exists(Path.Combine(root, "location.txt")))
            throw new InvalidOperationException("Custom core locations use the administrative GUI.");

        string core = Path.Combine(root, "core");
        ValidateImage(core, image);
        CheckTree(new DirectoryInfo(core));
    }

    private static string CoreImage()
    {
        using (var key = Registry.LocalMachine.OpenSubKey(Services + "zapret"))
            return key == null ? null : key.GetValue("ImagePath", null,
                RegistryValueOptions.DoNotExpandEnvironmentNames) as string;
    }

    private static void CheckTree(DirectoryInfo directory)
    {
        CheckEntry(directory);
        foreach (var entry in directory.EnumerateFileSystemInfos())
        {
            var child = entry as DirectoryInfo;
            if (child == null)
                CheckEntry(entry);
            else
                CheckTree(child);
        }
    }

    private static bool Trusted(SecurityIdentifier sid)
    {
        return sid == SystemSid || sid == AdminSid || sid == InstallerSid;
    }

    private static void CheckEntry(FileSystemInfo entry)
    {
        if (!entry.Exists || (entry.Attributes & FileAttributes.ReparsePoint) != 0)
            throw new InvalidOperationException("Missing or redirected file: " + entry.Name);
        var directory = entry as DirectoryInfo;
        const AccessControlSections sections = AccessControlSections.Access | AccessControlSections.Owner;
        FileSystemSecurity permissions = directory == null
            ? (FileSystemSecurity)((FileInfo)entry).GetAccessControl(sections)
            : directory.GetAccessControl(sections);
        var descriptor = new RawSecurityDescriptor(permissions.GetSecurityDescriptorBinaryForm(), 0);
        if (!Trusted(descriptor.Owner) || descriptor.DiscretionaryAcl == null)
            throw new InvalidOperationException("Untrusted owner or missing DACL: " + entry.Name);

        const uint mutation = 0x500D0156; // generic write/all, data and metadata writes, delete, DACL, owner
        foreach (GenericAce entryAce in descriptor.DiscretionaryAcl)
        {
            if ((entryAce.AceFlags & AceFlags.InheritOnly) != 0)
                continue;
            var ace = entryAce as QualifiedAce;
            if (ace == null || (ace.AceQualifier == AceQualifier.AccessAllowed &&
                ((uint)ace.AccessMask & mutation) != 0 && !Trusted(ace.SecurityIdentifier)))
                throw new InvalidOperationException("File is writable outside the administrator group: " + entry.Name);
        }
    }

    private static void ValidateImage(string core, string image)
    {
        if (String.IsNullOrEmpty(image) || image[0] != '"')
            throw new InvalidOperationException("The registered core command is not quoted.");
        string[] args = SplitCommandLine(image);
        string exe = Path.Combine(core, "bin", "winws2.exe");
        if (args.Length < 2 || !String.Equals(args[0], exe, StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("Only winws2 in the protected installation may be delegated.");

        CheckEntry(new FileInfo(exe));

        for (int i = 1; i < args.Length; i++)
        {
            string arg = args[i];
            if (!arg.StartsWith("--", StringComparison.Ordinal))
                throw new InvalidOperationException("Unexpected positional core argument.");
            int eq = arg.IndexOf('=');
            string key = eq < 0 ? arg.Substring(2) : arg.Substring(2, eq - 2);
            string value = eq < 0 ? "" : arg.Substring(eq + 1);
            if (FileOptions.Contains(key))
                CheckArgumentFile(core, value);
            else if (key == "lua-init" && value.StartsWith("@", StringComparison.Ordinal))
                CheckArgumentFile(core, value.Substring(1));
            else if (key == "blob" && HexBlob.IsMatch(value))
                continue;
            else if (!ValueOptions.Contains(key) || !PlainValue.IsMatch(value) || value.Contains("/"))
                throw new InvalidOperationException("Unsupported protected core option: --" + key);
        }
    }

    private static void CheckArgumentFile(string core, string path)
    {
        if (path.Length < 3 || path[1] != ':' || path[2] != '\\' || path.IndexOf(':', 2) >= 0)
            throw new InvalidOperationException("A core option refers to a non-absolute file.");
        string resolved = Path.GetFullPath(path);
        if (!resolved.StartsWith(core + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("A core option refers to a file outside the protected directory.");
        CheckEntry(new FileInfo(resolved));
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CommandLineToArgvW(string commandLine, out int count);

    [DllImport("kernel32.dll")]
    private static extern IntPtr LocalFree(IntPtr pointer);

    private static string[] SplitCommandLine(string commandLine)
    {
        int count;
        IntPtr args = CommandLineToArgvW(commandLine, out count);
        if (args == IntPtr.Zero)
            throw new Win32Exception(Marshal.GetLastWin32Error());
        try
        {
            var result = new string[count];
            for (int i = 0; i < count; i++)
                result[i] = Marshal.PtrToStringUni(Marshal.ReadIntPtr(args, i * IntPtr.Size));
            return result;
        }
        finally { LocalFree(args); }
    }
}
