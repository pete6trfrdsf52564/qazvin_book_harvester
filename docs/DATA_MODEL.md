# مدل داده

نسخه طرح پایگاه داده: `2` (در `PRAGMA user_version` و جدول `meta`). پایگاه داده‌های نسخه ۱ هنگام باز شدن خودکار مهاجرت داده می‌شوند.

## جدول‌های کتاب‌شناختی

| جدول | محتوا |
|---|---|
| `books` | یک ردیف برای هر رکورد منبع. `source_key` کلید منبع است (`simorgh:<server>:<db>:<mfn>`) و `stable_id` شناسه کوتاه و دائمی برای اپ است. ستون‌ها: عنوان و `title_normalized`، عنوان فرعی، پدیدآور اصلی، ناشر، محل و سال نشر (`year_int` عددی)، ویرایش، موضوع، ISBN و `isbn_normalized` (ISBN-13) و `isbn_valid`، ISSN، زبان، توضیحات، چکیده، مشخصات ظاهری، `page_count`، شماره بازیابی، نوع مدرک |
| `authors`، `book_authors` | پدیدآوران به‌صورت رابطه‌ای با ترتیب |
| `subjects`، `book_subjects` | موضوع‌ها به‌صورت رابطه‌ای با ترتیب |
| `book_fields` | همه فیلدهای برچسب‌دار کارت نتیجه (`result`) و فرم کامل (`full_record`)، تا هیچ فیلدی با تغییر برچسب از دست نرود |
| `raw_responses` | HTML خام کارت و فرم کامل، با هش SHA-256 و بدون تکرار، برای بهبود parser در آینده |
| `book_changes` | تاریخچه تغییر هش محتوای هر رکورد |
| `books_fts` | شاخص FTS5 (`unicode61 remove_diacritics 2`) روی عنوان، پدیدآوران، موضوع، ناشر، توضیحات و سایر فراداده، پس از نرمال‌سازی فارسی |

## ستون‌های کیفیت و منشأ در `books`

`content_hash` (تشخیص تغییر)، `card_hash` (تصمیم برای دانلود دوباره فرم کامل)، `dup_fingerprint` (تشخیص تکراری)، `quality_flags_json`، `missing_fields_json`، `is_complete`، `first_query_text`، `extracted_at`، `first_seen_at`، `last_seen_at`، `updated_at`، `last_run_id`، `record_url`، `source_server`، `source_db_id`، `source_mfn`.

## جدول‌های وضعیت خزش

| جدول | محتوا |
|---|---|
| `search_queries` | هر جستجو با فیلترها (`params_json`)، وضعیت، تعداد نتایج، آخرین صفحه و تعداد تلاش |
| `query_books` | ارتباط هر جستجو با رکوردهای پیداشده |
| `crawl_pages` | صفحه‌های پردازش‌شده هر جستجو |
| `failed_records` | رکوردها و صفحه‌های ناموفق، تعداد تلاش و زمان رفع خطا |
| `crawl_runs` | هر اجرا با وضعیت (`completed`، `interrupted`، `blocked`، `stopped`)، محیط اجرا و آمار |

## خارج از محدوده

هیچ جدولی برای نسخه‌های فیزیکی، امانت، موجودی، تصویر جلد یا فایل کتاب وجود ندارد.
