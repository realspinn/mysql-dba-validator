//! The few Windows calls the window needs.

use std::io::{Error, Result};
use std::os::windows::io::AsRawHandle;
use std::path::Path;
use std::process::Child;
use std::ptr::{null, null_mut};
use std::time::Duration;

use windows_sys::Win32::Foundation::{CloseHandle, HWND, INVALID_HANDLE_VALUE, WAIT_ABANDONED, WAIT_OBJECT_0};
use windows_sys::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Thread32First, Thread32Next, TH32CS_SNAPTHREAD, THREADENTRY32,
};
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK,
};
use windows_sys::Win32::System::Threading::{
    CreateMutexW, OpenProcess, OpenThread, QueryFullProcessImageNameW, ResumeThread, WaitForSingleObject,
    CREATE_NO_WINDOW, CREATE_SUSPENDED, PROCESS_QUERY_LIMITED_INFORMATION, THREAD_SUSPEND_RESUME,
};
use windows_sys::Win32::UI::Shell::ShellExecuteW;
use windows_sys::Win32::UI::WindowsAndMessaging::{
    FindWindowExW, GetWindowThreadProcessId, IsIconic, IsWindowVisible, MessageBoxW, SetForegroundWindow, ShowWindow, MB_ICONERROR, MB_SETFOREGROUND,
    SW_RESTORE, SW_SHOWNORMAL,
};

pub const SUSPENDED_WITHOUT_WINDOW: u32 = CREATE_SUSPENDED | CREATE_NO_WINDOW;

fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(Some(0)).collect()
}

pub fn error(title: &str, message: &str) {
    unsafe { MessageBoxW(null_mut(), wide(message).as_ptr(), wide(title).as_ptr(), MB_ICONERROR | MB_SETFOREGROUND) };
}

/// Open an https address with the default browser.
pub fn open(url: &str) {
    unsafe { ShellExecuteW(null_mut(), wide("open").as_ptr(), wide(url).as_ptr(), null(), null(), SW_SHOWNORMAL) };
}

/// True when this is the only window of this user's session. `wait` is how long to wait
/// for the previous one to close (after an update). The mutex lives as long as the process.
pub fn single_instance(wait: Option<Duration>) -> bool {
    unsafe {
        let mutex = CreateMutexW(null(), 0, wide("Local\\MySQLDBAValidator.Desktop").as_ptr());
        if mutex.is_null() {
            return true;
        }
        let millis = wait.map_or(0, |d| d.as_millis() as u32);
        matches!(WaitForSingleObject(mutex, millis), WAIT_OBJECT_0 | WAIT_ABANDONED)
    }
}

/// Bring this program's other window to the front. Matched by title and by program: a
/// folder window of the install directory has the same title.
pub fn focus(title: &str) {
    unsafe {
        let title = wide(title);
        let mut window = FindWindowExW(null_mut(), null_mut(), null(), title.as_ptr());
        while !window.is_null() && (IsWindowVisible(window) == 0 || !same_program(window)) {
            window = FindWindowExW(null_mut(), window, null(), title.as_ptr());
        }
        if !window.is_null() {
            if IsIconic(window) != 0 {
                ShowWindow(window, SW_RESTORE);
            }
            SetForegroundWindow(window);
        }
    }
}

/// The window belongs to a process running an executable with this one's name.
fn same_program(window: HWND) -> bool {
    let own = std::env::current_exe().ok().and_then(|p| p.file_name().map(|n| n.to_owned()));
    let mut id = 0;
    unsafe {
        GetWindowThreadProcessId(window, &mut id);
        let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, id);
        if process.is_null() {
            return false;
        }
        let mut path = [0u16; 1024];
        let mut length = path.len() as u32;
        let ok = QueryFullProcessImageNameW(process, 0, path.as_mut_ptr(), &mut length);
        CloseHandle(process);
        ok != 0
            && Path::new(&String::from_utf16_lossy(&path[..length as usize])).file_name().map(|n| n.to_owned()) == own
    }
}

/// A job whose only handle this process keeps: Windows ends the child when it closes.
pub fn bind_to_this_process(child: &Child) -> Result<()> {
    unsafe {
        let job = CreateJobObjectW(null(), null());
        if job.is_null() {
            return Err(Error::last_os_error());
        }
        let mut limits: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
        limits.BasicLimitInformation.LimitFlags =
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK;
        let size = std::mem::size_of_val(&limits) as u32;
        if SetInformationJobObject(job, JobObjectExtendedLimitInformation, (&raw const limits).cast(), size) == 0
            || AssignProcessToJobObject(job, child.as_raw_handle()) == 0
        {
            return Err(Error::last_os_error());
        }
        Ok(())
    }
}

/// Resume a process created suspended (the standard library keeps no thread handle).
pub fn resume(process: u32) -> Result<()> {
    unsafe {
        let snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
        if snapshot == INVALID_HANDLE_VALUE {
            return Err(Error::last_os_error());
        }
        let mut entry: THREADENTRY32 = std::mem::zeroed();
        entry.dwSize = std::mem::size_of::<THREADENTRY32>() as u32;
        let mut resumed = false;
        let mut more = Thread32First(snapshot, &mut entry);
        while more != 0 {
            if entry.th32OwnerProcessID == process {
                let thread = OpenThread(THREAD_SUSPEND_RESUME, 0, entry.th32ThreadID);
                if !thread.is_null() {
                    resumed |= ResumeThread(thread) != u32::MAX;
                    CloseHandle(thread);
                }
            }
            more = Thread32Next(snapshot, &mut entry);
        }
        CloseHandle(snapshot);
        if resumed {
            Ok(())
        } else {
            Err(Error::other("the engine process could not be resumed"))
        }
    }
}
