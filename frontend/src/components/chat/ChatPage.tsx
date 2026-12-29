import { useState } from "react";
import { getStoredCustomer, logout, type CustomerSession } from "../../lib/customer";
import { ChatWindow } from "./ChatWindow";
import { EmailGate } from "./EmailGate";

export function ChatPage() {
  const [customer, setCustomer] = useState<CustomerSession | null>(getStoredCustomer);

  if (!customer) {
    return <EmailGate onLogin={setCustomer} />;
  }

  return (
    <ChatWindow
      key={customer.email}
      customer={customer}
      onSignedOut={() => {
        void logout();
        setCustomer(null);
      }}
    />
  );
}
