import { API } from "./api.js";

const forms = [...document.querySelectorAll("form[data-auth-action]")];
const csrfUnavailableMessage =
  "Secure form setup is unavailable. Please reload this page and try again.";
let csrfReady = false;

function showStatus(form, message, state = "error") {
  const status = form.querySelector("[data-status]");
  if (!status) return;
  status.textContent = message;
  status.dataset.state = state;
}

function formValue(form, name) {
  const value = new FormData(form).get(name);
  return typeof value === "string" ? value : "";
}

function getSubmission(form, action) {
  if (action === "register") {
    return {
      url: "/api/auth/register",
      payload: {
        username: formValue(form, "username"),
        email: formValue(form, "email"),
        password: formValue(form, "password")
      }
    };
  }
  if (action === "login") {
    return {
      url: "/api/auth/login",
      payload: {
        username_or_email: formValue(form, "username_or_email"),
        password: formValue(form, "password")
      }
    };
  }
  if (action === "verify-email") {
    return {
      url: "/api/auth/verify-email",
      payload: {
        email: formValue(form, "email"),
        code: formValue(form, "code")
      }
    };
  }
  if (action === "resend-verification") {
    return {
      url: "/api/auth/resend-verification",
      payload: { email: formValue(form, "email") }
    };
  }
  if (action === "forgot-password") {
    return {
      url: "/api/auth/forgot-password",
      payload: { email: formValue(form, "email") }
    };
  }
  if (action === "reset-password") {
    return {
      url: "/api/auth/reset-password",
      payload: {
        email: formValue(form, "email"),
        reset_code: formValue(form, "reset_code"),
        new_password: formValue(form, "new_password")
      }
    };
  }
  return null;
}

async function submitForm(form) {
  const action = form.dataset.authAction;
  const submit = form.querySelector('button[type="submit"]');
  if (!csrfReady) {
    showStatus(form, csrfUnavailableMessage);
    return;
  }

  if (submit) submit.disabled = true;
  showStatus(form, "");

  try {
    if (action === "logout") {
      await API.post("/api/auth/logout");
      API.setCsrfToken("");
      window.location.assign("/");
      return;
    }
    if (action === "demo") {
      const response = await API.post("/api/demo");
      if (!response || typeof response.csrf_token !== "string" || !response.csrf_token) {
        throw new Error("The demo session response was incomplete. Please try again.");
      }
      API.setCsrfToken(response.csrf_token);
      window.location.assign("/workspace");
      return;
    }

    const submission = getSubmission(form, action);
    if (!submission) {
      showStatus(form, "This account action is not available.");
      return;
    }

    const response = await API.post(submission.url, submission.payload);
    if (action === "login") {
      if (
        !response ||
        typeof response.csrf_token !== "string" ||
        !response.csrf_token
      ) {
        throw new Error("The sign-in response was incomplete. Please try again.");
      }
      API.setCsrfToken(response.csrf_token);
      form.reset();
      window.location.assign("/workspace");
      return;
    }

    if (!response || typeof response.message !== "string" || !response.message) {
      throw new Error("The server returned an incomplete response. Please try again.");
    }
    showStatus(form, response.message, "success");
    form.reset();
  } catch (error) {
    showStatus(
      form,
      error instanceof Error ? error.message : "The request could not be completed."
    );
  } finally {
    if (submit) submit.disabled = false;
  }
}

for (const form of forms) {
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    void submitForm(form);
  });
}

async function initializeCsrf() {
  try {
    const response = await API.get("/api/auth/csrf");
    if (
      !response ||
      typeof response.csrf_token !== "string" ||
      !response.csrf_token
    ) {
      throw new Error(csrfUnavailableMessage);
    }
    API.setCsrfToken(response.csrf_token);
    csrfReady = true;
  } catch {
    for (const form of forms) {
      showStatus(form, csrfUnavailableMessage);
    }
  }
}

void initializeCsrf();
