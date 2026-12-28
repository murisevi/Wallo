/** What disconnecting Interactive Brokers does and does not do. */
export function BrokerDisconnectNotice() {
  return (
    <p className="text-xs leading-relaxed text-[#303333]">
      Esta acción elimina de Wallo el token Flex cifrado y el historial de inversiones importado.{' '}
      <strong>No desactiva Flex Web Service en Interactive Brokers</strong>: si quieres cortar el
      acceso por completo, revoca o desactiva también el token en el Client Portal de Interactive
      Brokers.
    </p>
  );
}
