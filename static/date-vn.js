/* Apyko Agency — ô nhập ngày DD/MM/YYYY + giờ HH:MM (24 giờ) kiểu Việt Nam.
 *
 * Vì sao cần file này: <input type="date"> hiển thị theo ngôn ngữ của
 * trình duyệt trên từng máy (máy để tiếng Anh -> MM/DD/YYYY), HTML/CSS
 * không ép được định dạng. Giải pháp: dùng ô text có class "date-vn" /
 * "time-vn", file này lo mặt nạ gõ + đổi định dạng hiển thị.
 *
 * Hợp đồng dữ liệu KHÔNG đổi: server luôn nhận ISO "YYYY-MM-DD" (ngày)
 * và "HH:MM" (giờ) như trước:
 * - Khi tải trang: value ISO của ô date-vn được hiển thị lại DD/MM/YYYY.
 * - Khi form submit (bắt ở phase capture): đổi ngược DD/MM/YYYY -> ISO
 *   ngay trong field rồi form mới gửi đi (kể cả form gửi bằng fetch —
 *   handler của trang chạy ở phase bubble, sau capture).
 * - Ngày gõ sai (32/13/2026, 29/02/2026, thiếu phần...) -> chặn submit,
 *   viền đỏ + alert tiếng Việt. Ô rỗng không bắt buộc -> để rỗng.
 */
(function () {
  "use strict";

  function pad2(n) {
    return (n < 10 ? "0" : "") + n;
  }

  function isLeap(y) {
    return (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0;
  }

  function daysInMonth(y, m) {
    var days = [31, isLeap(y) ? 29 : 28, 31, 30, 31, 30,
                31, 31, 30, 31, 30, 31];
    return days[m - 1];
  }

  function isRealDate(y, m, d) {
    return m >= 1 && m <= 12 && d >= 1 && d <= daysInMonth(y, m);
  }

  /* "2026-10-20" -> "20/10/2026". Không phải ISO ngày thật -> trả nguyên. */
  function isoToVN(iso) {
    var s = String(iso == null ? "" : iso).trim();
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
    if (!m) return iso;
    if (!isRealDate(+m[1], +m[2], +m[3])) return iso;
    return m[3] + "/" + m[2] + "/" + m[1];
  }

  /* "20/10/2026" (hoặc "2/3/2026") -> "2026-10-20".
   * Đã là ISO ngày thật -> giữ nguyên (hàm dùng lặp lại an toàn).
   * Sai định dạng / ngày không có thật -> null. Chuỗi rỗng -> "". */
  function vnToISO(vn) {
    var s = String(vn == null ? "" : vn).trim();
    if (!s) return "";
    var iso = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
    if (iso) {
      return isRealDate(+iso[1], +iso[2], +iso[3]) ? s : null;
    }
    var m = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(s);
    if (!m) return null;
    var d = +m[1], mo = +m[2], y = +m[3];
    if (!isRealDate(y, mo, d)) return null;
    return y + "-" + pad2(mo) + "-" + pad2(d);
  }

  /* Cộng/trừ ngày trên ISO (dùng UTC để không lệ thuộc múi giờ/DST).
   * Nhận cả DD/MM/YYYY cho tiện gọi từ form; sai ngày -> null. */
  function addDays(value, delta) {
    var iso = vnToISO(value);
    if (!iso) return null;
    var p = iso.split("-");
    var d = new Date(Date.UTC(+p[0], +p[1] - 1, +p[2]));
    d.setUTCDate(d.getUTCDate() + Number(delta || 0));
    return d.getUTCFullYear() + "-" + pad2(d.getUTCMonth() + 1) + "-" +
           pad2(d.getUTCDate());
  }

  /* Ngày hôm nay theo giờ máy của user (không dùng toISOString vì đó là
   * ngày UTC — rạng sáng giờ VN sẽ bị lùi một ngày). */
  function todayISO(now) {
    var d = now || new Date();
    return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" +
           pad2(d.getDate());
  }

  function isValidTime(s) {
    var m = /^(\d{1,2}):(\d{2})$/.exec(String(s == null ? "" : s).trim());
    if (!m) return false;
    return +m[1] <= 23 && +m[2] <= 59;
  }

  /* "9:05" -> "09:05"; sai -> null; rỗng -> "". */
  function normTime(s) {
    var t = String(s == null ? "" : s).trim();
    if (!t) return "";
    if (!isValidTime(t)) return null;
    var m = /^(\d{1,2}):(\d{2})$/.exec(t);
    return pad2(+m[1]) + ":" + m[2];
  }

  /* ---------------- mặt nạ khi gõ ---------------- */

  /* Mặt nạ theo TỪNG PHẦN ngày/tháng/năm, không gom toàn bộ chữ số rồi
   * chia lại: xóa một số ở phần ngày/tháng không làm phần sau bị xô lệch
   * (VD "20/12/2026" xóa số 0 -> "2/12/2026", rời ô mới chuẩn hóa 02).
   * Gõ/dán 8 số liên tục vẫn tự tách DD/MM/YYYY; phần nào gõ thừa số
   * thì số thừa tràn sang phần kế (gõ liên tục qua dấu / không cần dừng). */
  var DATE_CAPS = [2, 2, 4];

  function dateSegments(raw) {
    var s = String(raw == null ? "" : raw).trim();
    var parts;
    if (s.indexOf("/") >= 0) {
      parts = s.split("/").map(function (p) { return p.replace(/\D/g, ""); });
    } else {
      var digits = s.replace(/\D/g, "").slice(0, 8);
      parts = [digits.slice(0, 2), digits.slice(2, 4), digits.slice(4, 8)];
      while (parts.length && !parts[parts.length - 1]) parts.pop();
    }
    var out = ["", "", ""];
    var carry = "";
    for (var i = 0; i < 3; i++) {
      var seg = carry + (parts[i] || "");
      if (i === 2 && parts.length > 3) seg += parts.slice(3).join("");
      out[i] = seg.slice(0, DATE_CAPS[i]);
      carry = seg.slice(DATE_CAPS[i]);
    }
    var count = Math.min(Math.max(parts.length, 1), 3);
    for (var j = 2; j >= 0; j--) {
      if (out[j]) { count = Math.max(count, j + 1); break; }
    }
    return { segments: out, count: count };
  }

  function joinDateSegments(segments, count) {
    return segments.slice(0, count).join("/");
  }

  function maskDateValue(raw) {
    var s = String(raw == null ? "" : raw).trim();
    if (!s) return "";
    if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return isoToVN(s);  // dán ISO -> VN
    var parsed = dateSegments(s);
    return joinDateSegments(parsed.segments, parsed.count);
  }

  function digitIndexAt(value, caret) {
    return String(value).slice(0, caret).replace(/\D/g, "").length;
  }

  /* Vị trí con trỏ sau khi đã qua `digitIndex` chữ số. afterSlash=true thì
   * nhảy qua dấu / ngay sau (dùng khi gõ xuôi qua hết một phần). */
  function caretAfterDigits(value, digitIndex, afterSlash) {
    var seen = 0;
    for (var i = 0; i < value.length; i++) {
      if (seen === digitIndex) {
        return afterSlash && value[i] === "/" ? i + 1 : i;
      }
      if (/\d/.test(value[i])) seen++;
    }
    return value.length;
  }

  /* Phần (0=ngày,1=tháng,2=năm) + vị trí trong phần tại con trỏ. */
  function segmentAt(value, caret) {
    var before = String(value).slice(0, caret);
    var seg = Math.min(before.split("/").length - 1, 2);
    var segStart = before.lastIndexOf("/") + 1;
    return {
      index: seg,
      offset: before.slice(segStart).replace(/\D/g, "").length,
      start: segStart
    };
  }

  /* Gõ một chữ số khi phần đang đứng đã đủ số: ghi đè số tại con trỏ thay
   * vì chèn đẩy các phần sau (sửa một phần ngày không phá phần còn lại).
   * Con trỏ ở cuối phần đầy -> ghi vào đầu phần kế. Trả null nếu để trình
   * duyệt tự chèn như thường (phần chưa đầy). */
  function overwriteDateDigit(value, caret, digit) {
    var parsed = dateSegments(value);
    var segments = parsed.segments.slice();
    var at = segmentAt(value, caret);
    var seg = at.index, offset = at.offset;
    if (segments[seg].length < DATE_CAPS[seg]) return null;
    if (offset >= DATE_CAPS[seg]) {
      if (seg === 2) return { value: value, caret: caret };  // năm đã đủ: bỏ qua
      seg += 1;
      offset = 0;
      if (segments[seg].length < DATE_CAPS[seg]) {
        segments[seg] = digit + segments[seg];
        var grown = joinDateSegments(segments, Math.max(parsed.count, seg + 1));
        return { value: grown, caret: caretAfterDigits(grown,
                 digitIndexAt(grown, grown.length) -
                 (segments[2].length + (seg === 0 ? segments[1].length : 0)) + 1,
                 true) };
      }
    }
    segments[seg] = segments[seg].slice(0, offset) + digit +
                    segments[seg].slice(offset + 1);
    var out = joinDateSegments(segments, Math.max(parsed.count, seg + 1));
    var digitsBefore = 0;
    for (var i = 0; i < seg; i++) digitsBefore += segments[i].length;
    return { value: out,
             caret: caretAfterDigits(out, digitsBefore + offset + 1, true) };
  }

  /* Backspace/Delete ngay tại dấu /: xóa số kề dấu / trong đúng phần đó
   * (không kẹt ở dấu /, không xô lệch phần còn lại). */
  function deleteAtDateSeparator(value, caret, direction) {
    var parsed = dateSegments(value);
    var segments = parsed.segments.slice();
    var at = segmentAt(value, caret);
    if (direction < 0) {  // Backspace, con trỏ ngay sau dấu /
      if (caret === 0 || value[caret - 1] !== "/" || at.index === 0) return null;
      var prev = at.index - 1;
      if (!segments[prev]) return { value: value, caret: caret - 1 };
      segments[prev] = segments[prev].slice(0, -1);
      var outB = joinDateSegments(segments, parsed.count);
      return { value: outB, caret: outB.indexOf("/", 0) >= 0 && prev === 0
                 ? segments[0].length
                 : segments[0].length + 1 + segments[1].length };
    }
    // Delete, con trỏ ngay trước dấu /
    if (value[caret] !== "/" || at.index >= 2) return null;
    var next = at.index + 1;
    if (!segments[next]) return { value: value, caret: caret + 1 };
    segments[next] = segments[next].slice(1);
    var outF = joinDateSegments(segments, parsed.count);
    return { value: outF, caret: caret + 1 };
  }

  /* Gõ dấu /: phần mới có 1 số -> tự thêm 0 phía trước rồi sang phần kế
   * (gõ "2/3/2026" ra "02/03/2026"); phần đã đủ -> nhảy qua dấu / sẵn có. */
  function slashDateSegment(value, caret) {
    var parsed = dateSegments(value);
    var segments = parsed.segments.slice();
    var at = segmentAt(value, caret);
    if (value[caret] === "/") return { value: value, caret: caret + 1 };
    if (segments[at.index].length === 1 && at.offset === 1 && at.index < 2) {
      segments[at.index] = "0" + segments[at.index];
      var count = Math.max(parsed.count, at.index + 2);
      var out = joinDateSegments(segments, count);
      var digitsBefore = 0;
      for (var i = 0; i <= at.index; i++) digitsBefore += segments[i].length;
      return { value: out, caret: caretAfterDigits(out, digitsBefore, true) };
    }
    if (at.offset >= segments[at.index].length && at.index < 2 &&
        parsed.count > at.index + 1) {
      var digits = 0;
      for (var j = 0; j <= at.index; j++) digits += segments[j].length;
      return { value: value, caret: caretAfterDigits(value, digits, true) };
    }
    return { value: value, caret: caret };  // dấu / thừa: bỏ qua
  }

  function maskDate(input, ev, forcedCaret) {
    var raw = input.value;
    var caret = input.selectionStart == null ? raw.length : input.selectionStart;
    var digitIndex = digitIndexAt(raw, caret);
    var formatted = maskDateValue(raw);
    if (formatted !== raw) input.value = formatted;
    var nextCaret;
    if (forcedCaret != null) {
      nextCaret = Math.min(forcedCaret, formatted.length);
    } else {
      var insertText = ev && ev.inputType === "insertText";
      nextCaret = caretAfterDigits(
        formatted, digitIndex,
        insertText && (digitIndex === 2 || digitIndex === 4));
    }
    if (typeof document !== "undefined" && document.activeElement === input &&
        input.setSelectionRange) {
      try { input.setSelectionRange(nextCaret, nextCaret); } catch (e) { /* bỏ qua */ }
    }
    refreshDateValidity(input);
  }

  function maskTime(input) {
    var raw = input.value;
    var full = /^(\d{1,2}):(\d{2})$/.exec(raw.trim());
    if (full) {
      input.value = pad2(+full[1]) + ":" + full[2];
      return;
    }
    var digits = raw.replace(/\D/g, "").slice(0, 4);
    var out = digits;
    if (digits.length > 2) out = digits.slice(0, 2) + ":" + digits.slice(2);
    input.value = out;
  }

  /* ---------------- trạng thái lỗi ---------------- */

  function markInvalid(input, message) {
    input.setAttribute("aria-invalid", "true");
    input.classList.add("input-invalid");
    if (message && input.setCustomValidity) input.setCustomValidity(message);
  }

  function clearInvalid(input) {
    input.removeAttribute("aria-invalid");
    input.classList.remove("input-invalid");
    if (input.setCustomValidity) input.setCustomValidity("");
  }

  function fieldLabel(input) {
    var aria = input.getAttribute ? input.getAttribute("aria-label") : "";
    if (aria) return "Ô \"" + aria + "\"";
    var lab = input.closest ? input.closest("label") : null;
    var text = "";
    if (lab) {
      text = (lab.textContent || "").replace(/\s+/g, " ").trim();
      // Bỏ phần giá trị đang gõ nếu label bọc cả input (textContent gồm cả)
      text = text.replace(/[\d/:]+$/, "").trim();
    }
    if (!text) text = input.name || input.id || "";
    return text ? "Ô \"" + text + "\"" : "Ô ngày/giờ";
  }

  /* Kiểm 1 ô ngày. convert=true thì đổi value sang ISO khi hợp lệ.
   * Trả về null nếu ổn, hoặc câu lỗi tiếng Việt. */
  function checkDateField(input, convert) {
    var raw = input.value.trim();
    if (!raw) {
      if (input.required) {
        var emptyMsg = fieldLabel(input) +
          ": chưa nhập ngày (cần dạng DD/MM/YYYY).";
        markInvalid(input, emptyMsg);
        return emptyMsg;
      }
      clearInvalid(input);
      return null;
    }
    var iso = vnToISO(raw);
    if (iso === null) {
      var msg = fieldLabel(input) + ": ngày \"" + raw + "\" không đúng. " +
                "Hãy nhập dạng DD/MM/YYYY (ngày/tháng/năm) và là ngày có thật.";
      markInvalid(input, msg);
      return msg;
    }
    clearInvalid(input);
    if (convert) input.value = iso;
    return null;
  }

  /* Trong lúc gõ: ngày đã đủ mà không có thật (32/13/2026) -> viền đỏ +
   * câu lỗi rõ ràng ngay, không lặng lẽ đổi sang ngày khác. Ngày đang gõ
   * dở thì chưa báo lỗi. */
  function refreshDateValidity(input) {
    var raw = input.value.trim();
    if (!raw || vnToISO(raw)) { clearInvalid(input); return; }
    var digits = raw.replace(/\D/g, "").length;
    var complete = digits >= 8 || /^\d{1,2}\/\d{1,2}\/\d{4}$/.test(raw) ||
                   /^\d{4}-\d{2}-\d{2}$/.test(raw);
    if (complete) checkDateField(input, false);
    else clearInvalid(input);
  }

  function checkTimeField(input, convert) {
    var raw = input.value.trim();
    if (!raw) {
      if (input.required) {
        markInvalid(input);
        return fieldLabel(input) + ": chưa nhập giờ (cần dạng HH:MM).";
      }
      clearInvalid(input);
      return null;
    }
    var t = normTime(raw);
    if (t === null) {
      markInvalid(input);
      return fieldLabel(input) + ": giờ \"" + raw + "\" không đúng. " +
             "Hãy nhập dạng HH:MM (24 giờ, VD 08:30).";
    }
    clearInvalid(input);
    if (convert) input.value = t;
    return null;
  }

  /* ---------------- API cho script riêng của trang ----------------
   * (VD form GMV/Báo cáo ngày tự gán ngày bằng JS: dùng toDisplay khi gán
   * để ô hiện DD/MM/YYYY; khi đọc để gửi, form-submit capture đã đổi ISO.) */
  var api = {
    toDisplay: isoToVN,
    toISO: vnToISO,
    addDays: addDays,
    todayISO: todayISO,
    maskDateValue: maskDateValue,
    caretAfterDigits: caretAfterDigits,
    overwriteDateDigit: overwriteDateDigit,
    deleteAtDateSeparator: deleteAtDateSeparator,
    slashDateSegment: slashDateSegment,
    isValidTime: isValidTime,
    normTime: normTime,
    isRealDate: isRealDate
  };
  if (typeof window !== "undefined") window.DateVN = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;  // cho phép test bằng node
  }

  if (typeof document === "undefined") return;

  /* ---------------- khởi tạo khi tải trang ---------------- */

  function init() {
    var dates = document.querySelectorAll("input.date-vn");
    for (var i = 0; i < dates.length; i++) {
      if (dates[i].value) dates[i].value = isoToVN(dates[i].value);
    }
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  /* Áp một lần sửa do mặt nạ tự xử lý (ghi đè số, xóa tại dấu /, dán cả
   * ngày): đặt value + con trỏ rồi phát sự kiện input để các handler khác
   * của trang vẫn nhận được thay đổi như gõ tay. */
  function commitDateEdit(input, edit) {
    input.value = edit.value;
    if (input.setSelectionRange) {
      try { input.setSelectionRange(edit.caret, edit.caret); } catch (e) { /* bỏ qua */ }
    }
    if (input.dataset) input.dataset.dateCaret = String(edit.caret);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }

  /* Chặn trước những phím mà mặt nạ phải tự xử lý để không kẹt/xô lệch:
   * ghi đè số trong phần đã đầy, Backspace/Delete tại dấu /, gõ dấu /. */
  document.addEventListener("beforeinput", function (ev) {
    var t = ev.target;
    if (!t.classList || !t.classList.contains("date-vn")) return;
    if (t.selectionStart == null || t.selectionStart !== t.selectionEnd) return;
    var caret = t.selectionStart;
    var edit = null;
    if (ev.inputType === "insertText" && ev.data === "/") {
      edit = slashDateSegment(t.value, caret);
    } else if (ev.inputType === "insertText" && /^\d$/.test(ev.data || "")) {
      edit = overwriteDateDigit(t.value, caret, ev.data);
    } else if (ev.inputType === "deleteContentBackward") {
      edit = deleteAtDateSeparator(t.value, caret, -1);
    } else if (ev.inputType === "deleteContentForward") {
      edit = deleteAtDateSeparator(t.value, caret, 1);
    }
    if (!edit) return;
    ev.preventDefault();
    commitDateEdit(t, edit);
  });

  /* Dán một ngày trọn vẹn ("18/12/2026", "2/3/2026", "18122026", ISO)
   * -> thay cả ô, kể cả khi chưa bôi chọn. Dán một phần thì để mặc định. */
  document.addEventListener("paste", function (ev) {
    var t = ev.target;
    if (!t.classList || !t.classList.contains("date-vn")) return;
    var text = ev.clipboardData ? ev.clipboardData.getData("text") : "";
    var s = String(text || "").trim();
    var value = null;
    var full = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(s);
    if (full) {
      value = pad2(+full[1]) + "/" + pad2(+full[2]) + "/" + full[3];
    } else if (/^\d{4}-\d{2}-\d{2}$/.test(s)) {
      value = isoToVN(s);
    } else if (/^\d{8}$/.test(s)) {
      value = maskDateValue(s);
    }
    if (value == null) return;
    ev.preventDefault();
    commitDateEdit(t, { value: value, caret: value.length });
  });

  /* Mặt nạ gõ (ủy quyền sự kiện — chạy cho mọi ô date-vn/time-vn). */
  document.addEventListener("input", function (ev) {
    var t = ev.target;
    if (!t.classList) return;
    if (t.classList.contains("date-vn")) {
      var forced = null;
      if (t.dataset && t.dataset.dateCaret != null) {
        forced = Number(t.dataset.dateCaret);
        delete t.dataset.dateCaret;
      }
      maskDate(t, ev, forced);
    } else if (t.classList.contains("time-vn")) {
      maskTime(t);
      if (t.classList.contains("input-invalid")) checkTimeField(t, false);
    }
  });

  /* Rời ô: chuẩn hóa (thêm số 0) nếu đúng, đánh dấu đỏ + câu lỗi nếu sai.
   * (Trang Mẫu checklist lưu bằng nút bấm + fetch, không qua form submit,
   * nên kiểm ngay tại đây để user thấy lỗi trước khi bấm Lưu.) */
  document.addEventListener("focusout", function (ev) {
    var t = ev.target;
    if (!t.classList) return;
    if (t.classList.contains("date-vn")) {
      var raw = t.value.trim();
      if (raw) {
        var iso = vnToISO(raw);
        if (iso) { t.value = isoToVN(iso); clearInvalid(t); }
        else checkDateField(t, false);
      } else {
        clearInvalid(t);
      }
    } else if (t.classList.contains("time-vn")) {
      var v = t.value.trim();
      if (v) {
        var nt = normTime(v);
        if (nt) { t.value = nt; clearInvalid(t); }
        else markInvalid(t);
      } else {
        clearInvalid(t);
      }
    }
  });

  /* Chặn submit ở phase capture: kiểm TẤT CẢ ô ngày/giờ trong form trước,
   * ô nào sai -> chặn + alert; tất cả đúng -> đổi sang ISO ngay trong
   * field rồi để form gửi đi như bình thường. */
  document.addEventListener("submit", function (ev) {
    var form = ev.target;
    if (!form.querySelectorAll) return;
    var dates = form.querySelectorAll("input.date-vn");
    var times = form.querySelectorAll("input.time-vn");
    if (!dates.length && !times.length) return;

    var errors = [];
    var i, err;
    for (i = 0; i < dates.length; i++) {
      err = checkDateField(dates[i], false);
      if (err) errors.push(err);
    }
    for (i = 0; i < times.length; i++) {
      err = checkTimeField(times[i], false);
      if (err) errors.push(err);
    }
    if (errors.length) {
      ev.preventDefault();
      ev.stopPropagation();
      alert(errors[0]);
      var bad = form.querySelector("input.input-invalid");
      if (bad) bad.focus();
      return;
    }
    // Tất cả hợp lệ -> đổi sang ISO ngay trong field rồi mới gửi.
    for (i = 0; i < dates.length; i++) {
      if (dates[i].value.trim()) dates[i].value = vnToISO(dates[i].value);
    }
    for (i = 0; i < times.length; i++) {
      if (times[i].value.trim()) times[i].value = normTime(times[i].value);
    }
  }, true);
})();
