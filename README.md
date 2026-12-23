# mailtidy

A careful, Claude-assisted Gmail cleanup that runs on your own computer.

Open **Terminal** on a Mac and paste:

```
curl -fsSL https://raw.githubusercontent.com/nicklepore25/mailtidy/main/install.sh | bash
```

It walks you through everything, step by step:

1. **Sign in** with a Gmail *app password* (a 16-letter code made just for this; it opens the page for you).
2. **Tell Claude about yourself (optional).** A few sentences about your work, projects and people, so it
   knows what matters. It's used for this run only unless you choose to save it on your computer.
3. **Scan** (read-only). It finds your biggest senders, what's in Promotions, and the people you write to.
4. **Claude reviews your biggest senders** and suggests a plan. Claude sees sender names, counts and
   subject lines only, never the body of an email.
5. **You approve each part:**
   - **Trash** marketing and noise (it goes to Trash, recoverable for 30 days)
   - **File** important mail (bills, banks, travel, health...) into a few plain folders, out of the inbox
   - **Unsubscribe in bulk** from stores and mailing lists, biggest Primary-inbox offenders first
   - **Clear whole Gmail tabs:** Promotions, Social and Updates, each one: all, older than 30 days, or skip.
     Primary is never touched, and senders Claude marked as worth keeping are left out unless you say so
   - **Storage:** your Google storage, the senders taking the most space, and the biggest single emails

   At every step you can press Enter to accept, type numbers to skip, type `none`, or **just say what you
   want**, like *"delete these instead of filing them"*, *"be stricter with the shopping emails"* or
   *"keep anything from Target"*. Claude updates the plan, shows it again, and waits for you.
6. **Free the space now (optional):** Trash still counts against storage for 30 days. At the end it offers to
   permanently delete *only what this run trashed*. You have to type `DELETE`; otherwise it stays in Trash.
7. **Undo** anytime: `~/.mailtidy/bin/mailtidy undo` (for anything not permanently deleted)

**Short on storage?** Run only the storage part (no Claude, no API key needed):

```
curl -fsSL https://raw.githubusercontent.com/nicklepore25/mailtidy/main/install.sh | bash -s storage
```

## What it never does

- Permanently delete anything unless you type `DELETE` at the very end. Otherwise trashed mail stays in Gmail's Trash for 30 days.
- Touch **starred** mail, mail you already put in your own labels, or mail from **anyone you've written to**
  (and everyone at a work domain where you've written to two or more people, like an agency or office).
- Send your mail anywhere except Anthropic's API, and only sender names, counts and subject lines.
- Save passwords unless you say yes (then only in this Mac's Keychain). `mailtidy forget` removes them.
- Read any other file on your computer. Everything it keeps is in `~/.mailtidy`; delete that folder to remove it.

## What you need

- A Gmail account with 2-Step Verification on (needed for app passwords). Google Workspace accounts
  need IMAP and app passwords allowed by the admin.
- An Anthropic API key from [platform.claude.com](https://platform.claude.com), pasted when asked. A review
  usually costs well under a dollar. If you've already run `ant auth login`, it uses that instead.

## Commands

```
~/.mailtidy/bin/mailtidy              clean up (asks before every change)
~/.mailtidy/bin/mailtidy storage      free up space: biggest senders and emails (no Claude)
~/.mailtidy/bin/mailtidy --dry-run    show the plan, change nothing
~/.mailtidy/bin/mailtidy --no-folders cleanup and free space only (it also asks at the start)
~/.mailtidy/bin/mailtidy undo         reverse the last run
~/.mailtidy/bin/mailtidy forget       remove saved passwords from Keychain
```

When you're done, you can delete the app password at https://myaccount.google.com/apppasswords to cut off access.

## Tests

```
uv run --with anthropic --with pytest pytest tests
```

The tests use a fake Gmail and a fake Claude; nothing real is touched.

MIT licensed.
