//! The C interface: bytes in, bytes out. Python calls it through ctypes, without the interpreter's lock.
use std::cell::RefCell;
use std::panic::{catch_unwind, set_hook};
use std::sync::Once;

/// A fault's own message can hold text of the page (a slice inside a letter quotes the whole string), so it is neither
/// printed nor passed on: the reply names the place in this code.
static QUIET: Once = Once::new();
thread_local! { static PLACE: RefCell<String> = const { RefCell::new(String::new()) }; }

fn quiet() {
    QUIET.call_once(|| {
        set_hook(Box::new(|fault| {
            let place = fault.location().map(|at| format!("{}:{}", at.file(), at.line())).unwrap_or_default();
            PLACE.with(|kept| *kept.borrow_mut() = place);
        }));
    });
}

/// Raised with every change of what `read_html` and `read_capture` take or give; engine/core.py asks for the same number.
const INTERFACE: u32 = 10;
type Answer = Result<Vec<u8>, String>;

fn command(name: &str, data: &[u8]) -> Answer {
    match name {
        "check" => crate::bench::run(data),
        "show" => crate::bench::show(data),
        "patterns" => crate::bench::patterns_check(data),
        "letters" => Ok(crate::bench::letters_check()),
        "version" => Ok(format!("{{\"interface\":{INTERFACE},\"unicode\":\"{}\"}}", crate::tables::UNICODE).into_bytes()),
        #[cfg(feature = "trial")]
        "by_python" => crate::parcels::join::by_python::register(data),
        "read_html" => crate::parcels::join::entry::read_html(data),
        "read_capture" => crate::parcels::join::entry::read_capture(data),
        _ => Err(format!("no command {name}")),
    }
}

/// Runs `name` on `data`. Returns 0 and a reply to free with `hearth_free`; 1 when Python must read the page (the
/// reply says why); 2 on a fault.
///
/// # Safety
/// `name` and `data` point at that many readable bytes, `out` and `out_n` at writable places.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn hearth_call(name: *const u8, name_n: usize, data: *const u8, n: usize, out: *mut *mut u8, out_n: *mut usize) -> i32 {
    let (name, data) = unsafe { (std::slice::from_raw_parts(name, name_n), std::slice::from_raw_parts(data, n)) };
    quiet();
    let made = catch_unwind(|| command(std::str::from_utf8(name).unwrap_or(""), data));
    let (code, reply) = match made {
        Ok(Ok(r)) => (0, r),
        Ok(Err(why)) => (1, why.into_bytes()),
        Err(_) => (2, format!("a fault at {}", PLACE.with(|kept| kept.borrow().clone())).into_bytes()),
    };
    let reply = reply.into_boxed_slice();
    unsafe {
        *out_n = reply.len();
        *out = Box::into_raw(reply).cast();
    }
    code
}
/// # Safety
/// `p` and `n` are what `hearth_call` gave, once.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn hearth_free(p: *mut u8, n: usize) {
    drop(unsafe { Box::from_raw(std::ptr::slice_from_raw_parts_mut(p, n)) });
}
