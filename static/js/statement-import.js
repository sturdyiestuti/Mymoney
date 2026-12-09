export function registerStatementImporter(PAGES, API, shared) {
  const { CATEGORIES, h, card, field, table, emptyBox, confirmDialog, toast } = shared;

  PAGES["statement-import"] = {
    title: "PDF Statement Import",
    sub: "Review extracted transactions before explicitly importing them.",
    async render(root) {
      const fileInput = h("input", {
        type: "file",
        accept: ".pdf,application/pdf",
        "aria-label": "PDF bank statement"
      });
      const error = h("p", { class: "form-error", role: "alert" });
      const warningBox = h("div");
      const previewBox = h("div");
      const previewButton = h("button", {
        class: "btn primary",
        type: "button",
        text: "Preview statement"
      });
      const importButton = h("button", {
        class: "btn primary",
        type: "button",
        text: "Import selected transactions",
        disabled: true
      });
      let preview = null;
      let rows = [];

      function clearPreview() {
        preview = null;
        rows = [];
        warningBox.replaceChildren();
        previewBox.replaceChildren(emptyBox("No statement preview", "Choose a PDF to extract possible transactions."));
        importButton.disabled = true;
      }

      function drawRows() {
        importButton.disabled = !rows.some((row) => row.selected);
        if (!rows.length) {
          previewBox.replaceChildren(emptyBox("No transactions found", "The PDF did not contain rows with a supported date and amount."));
          return;
        }
        const body = rows.map((row) => {
          const date = h("input", {
            type: "date",
            value: row.date || "",
            "aria-label": "Transaction date"
          });
          const description = h("input", {
            type: "text",
            maxlength: "200",
            value: row.description,
            "aria-label": "Transaction description"
          });
          const amount = h("input", {
            type: "number",
            min: "1",
            step: "1",
            value: row.amount || "",
            "aria-label": "Transaction amount"
          });
          const category = h("select", { "aria-label": "Spending category" },
            CATEGORIES.map((name) => h("option", { value: name, text: name })));
          category.value = row.category;
          const selected = h("input", {
            type: "checkbox",
            checked: row.selected,
            "aria-label": "Select transaction for import"
          });
          const remove = h("button", {
            class: "btn sm danger",
            type: "button",
            text: "Remove",
            "aria-label": "Remove transaction",
            onclick: () => {
              rows = rows.filter((item) => item !== row);
              drawRows();
            }
          });
          selected.addEventListener("change", () => {
            row.selected = selected.checked;
            importButton.disabled = !rows.some((item) => item.selected);
          });
          date.addEventListener("change", () => { row.date = date.value; });
          description.addEventListener("input", () => { row.description = description.value; });
          amount.addEventListener("input", () => { row.amount = amount.value; });
          category.addEventListener("change", () => { row.category = category.value; });
          return h("tr", null,
            h("td", null, selected),
            h("td", null,
              row.requires_review
                ? h("span", { class: "badge warn", text: "Review required" })
                : h("span", { class: "badge pos", text: row.confidence + " confidence" })),
            h("td", null, date),
            h("td", null, description),
            h("td", null, amount),
            h("td", null, category),
            h("td", null, remove));
        });
        previewBox.replaceChildren(table(
          ["Import", "Check", "Date", "Description", "Amount", "Category", ""],
          body));
      }

      previewButton.addEventListener("click", async () => {
        error.textContent = "";
        clearPreview();
        const file = fileInput.files && fileInput.files[0];
        if (!file) {
          error.textContent = "Choose a PDF statement first.";
          return;
        }
        if (file.size > 10 * 1024 * 1024) {
          error.textContent = "The PDF exceeds the 10 MiB upload limit.";
          return;
        }
        const formData = new FormData();
        formData.append("file", file);
        previewButton.disabled = true;
        try {
          preview = await API.upload("/api/statement-import/preview", formData);
          rows = preview.transactions.map((transaction) => ({
            ...transaction,
            selected: !transaction.requires_review
          }));
          warningBox.replaceChildren(...preview.warnings.map((warning) =>
            h("p", { class: "alert notice", text: warning })));
          drawRows();
        } catch (exception) {
          error.textContent = exception.message;
        } finally {
          previewButton.disabled = false;
        }
      });

      importButton.addEventListener("click", () => {
        const selected = rows.filter((row) => row.selected);
        if (!preview || !selected.length) return;
        const invalid = selected.find((row) =>
          !row.date || !/^\d+$/.test(String(row.amount)) ||
          Number(row.amount) <= 0 || !row.description.trim());
        if (invalid) {
          error.textContent = "Complete a valid date, description, and positive whole amount for each selected row.";
          return;
        }
        error.textContent = "";
        confirmDialog(
          "Import selected transactions?",
          selected.length + " selected transaction" + (selected.length === 1 ? " will" : "s will") +
            " be added to Spending. Review any uncertain classifications. This action does not save unselected rows.",
          "Confirm import",
          async () => {
            const result = await API.post("/api/statement-import/import", {
              statement_id: preview.statement_id,
              transactions: selected.map((row) => ({
                source_index: row.source_index,
                date: row.date,
                description: row.description.trim(),
                amount: Number(row.amount),
                category: row.category
              }))
            });
            toast(result.duplicates_skipped
              ? result.imported + " imported · " + result.duplicates_skipped + " duplicate(s) skipped"
              : result.imported + " transaction(s) imported");
            clearPreview();
            fileInput.value = "";
          });
      });

      root.append(
        card({
          title: "Select a bank statement",
          sub: "PDF text is extracted locally by the server, held in memory only, and not sent to external AI services."
        },
        field("PDF file", fileInput),
        h("p", { class: "sub", text: "Maximum 10 MiB and 100 pages. Password-protected and image-only PDFs are not supported." }),
        h("div", { class: "actions", style: "margin-top:12px" }, previewButton),
        error),
        card({ title: "Extraction notes" }, warningBox),
        card({ title: "Review and select entries" },
          h("p", { class: "sub", text: "Nothing is saved until you select entries and confirm the import. Correct dates, descriptions, amounts, and categories before importing." }),
          previewBox,
          h("div", { class: "actions", style: "margin-top:12px" }, importButton)));
      clearPreview();
    }
  };
}
