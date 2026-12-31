//! Both protocols have the same selection events, with different proxy types.
//! Select one manager per connection and share the MIME and transfer logic.
use super::{ClipReader, Daemon};
use std::os::fd::BorrowedFd;
use wayland_client::{
    Connection, Dispatch, QueueHandle, delegate_noop, event_created_child,
    protocol::{wl_registry, wl_seat::WlSeat},
};
use wayland_protocols::ext::data_control::v1::client::{
    ext_data_control_device_v1::{self as ext_device, ExtDataControlDeviceV1 as ExtDevice},
    ext_data_control_manager_v1::ExtDataControlManagerV1 as ExtManager,
    ext_data_control_offer_v1::{self as ext_offer, ExtDataControlOfferV1 as ExtOffer},
    ext_data_control_source_v1::{self as ext_source, ExtDataControlSourceV1 as ExtSource},
};
use wayland_protocols_wlr::data_control::v1::client::{
    zwlr_data_control_device_v1::{self as wlr_device, ZwlrDataControlDeviceV1 as WlrDevice},
    zwlr_data_control_manager_v1::ZwlrDataControlManagerV1 as WlrManager,
    zwlr_data_control_offer_v1::{self as wlr_offer, ZwlrDataControlOfferV1 as WlrOffer},
    zwlr_data_control_source_v1::{self as wlr_source, ZwlrDataControlSourceV1 as WlrSource},
};

pub(super) enum Manager {
    Wlr(WlrManager),
    Ext(ExtManager),
}

#[derive(Clone, PartialEq)]
pub(super) enum Offer {
    Wlr(WlrOffer),
    Ext(ExtOffer),
}

pub(super) enum Owner {
    Wlr(WlrDevice, WlrSource),
    Ext(ExtDevice, ExtSource),
}

impl Manager {
    pub fn listen(self, seat: &WlSeat, qh: &QueueHandle<ClipReader>) {
        match self {
            Self::Wlr(manager) => {
                manager.get_data_device(seat, qh, ());
            }
            Self::Ext(manager) => {
                manager.get_data_device(seat, qh, ());
            }
        }
    }

    pub fn publish(self, seat: &WlSeat, qh: &QueueHandle<Daemon>, mimes: &[String]) -> Owner {
        match self {
            Self::Wlr(manager) => {
                let device = manager.get_data_device(seat, qh, ());
                let source = manager.create_data_source(qh, ());
                for mime in mimes {
                    source.offer(mime.clone());
                }
                device.set_selection(Some(&source));
                Owner::Wlr(device, source)
            }
            Self::Ext(manager) => {
                let device = manager.get_data_device(seat, qh, ());
                let source = manager.create_data_source(qh, ());
                for mime in mimes {
                    source.offer(mime.clone());
                }
                device.set_selection(Some(&source));
                Owner::Ext(device, source)
            }
        }
    }
}

impl Owner {
    pub fn destroy(self) {
        match self {
            Self::Wlr(device, source) => {
                source.destroy();
                device.destroy();
            }
            Self::Ext(device, source) => {
                source.destroy();
                device.destroy();
            }
        }
    }
}

impl Offer {
    pub fn receive(&self, mime: String, fd: BorrowedFd<'_>) {
        match self {
            Self::Wlr(offer) => offer.receive(mime, fd),
            Self::Ext(offer) => offer.receive(mime, fd),
        }
    }
}

macro_rules! registry {
    ($state:ty) => {
        delegate_noop!($state: ignore WlSeat);
        delegate_noop!($state: ignore WlrManager);
        delegate_noop!($state: ignore ExtManager);

        impl Dispatch<wl_registry::WlRegistry, ()> for $state {
            fn event(
                state: &mut Self,
                registry: &wl_registry::WlRegistry,
                event: wl_registry::Event,
                _: &(),
                _: &Connection,
                qh: &QueueHandle<Self>,
            ) {
                let wl_registry::Event::Global {name, interface, version} = event else { return };
                match interface.as_str() {
                    "wl_seat" if state.seat.is_none() => {
                        state.seat = Some(registry.bind(name, version.min(7), qh, ()));
                    }
                    "zwlr_data_control_manager_v1" => {
                        state.manager = Some(Manager::Wlr(registry.bind(name, version.min(2), qh, ())));
                    }
                    "ext_data_control_manager_v1" if state.manager.is_none() => {
                        state.manager = Some(Manager::Ext(registry.bind(name, 1, qh, ())));
                    }
                    _ => {}
                }
            }
        }
    };
}

registry!(ClipReader);
registry!(Daemon);

macro_rules! selection_events {
    ($kind:ident, $device:ident, $dev:ident, $offer:ident, $off:ident, $source:ident, $src:ident) => {
        impl Dispatch<$device, ()> for ClipReader {
            fn event(
                state: &mut Self,
                _: &$device,
                event: $dev::Event,
                _: &(),
                _: &Connection,
                _: &QueueHandle<Self>,
            ) {
                match event {
                    $dev::Event::DataOffer { id } => state.offers.push((Offer::$kind(id), Vec::new())),
                    $dev::Event::Selection { id } => state.selection = id.map(Offer::$kind),
                    _ => {}
                }
            }
            event_created_child!(ClipReader, $device, [$dev::EVT_DATA_OFFER_OPCODE => ($offer, ())]);
        }

        impl Dispatch<$offer, ()> for ClipReader {
            fn event(
                state: &mut Self,
                offer: &$offer,
                event: $off::Event,
                _: &(),
                _: &Connection,
                _: &QueueHandle<Self>,
            ) {
                if let $off::Event::Offer { mime_type } = event {
                    let key = Offer::$kind(offer.clone());
                    if let Some((_, mimes)) = state.offers.iter_mut().find(|(o, _)| o == &key) {
                        mimes.push(mime_type);
                    }
                }
            }
        }

        impl Dispatch<$device, ()> for Daemon {
            fn event(
                state: &mut Self,
                _: &$device,
                event: $dev::Event,
                _: &(),
                _: &Connection,
                _: &QueueHandle<Self>,
            ) {
                match event {
                    $dev::Event::DataOffer { id } => id.destroy(),
                    $dev::Event::Finished => state.cancelled = true,
                    _ => {}
                }
            }
            event_created_child!(Daemon, $device, [$dev::EVT_DATA_OFFER_OPCODE => ($offer, ())]);
        }

        delegate_noop!(Daemon: ignore $offer);

        impl Dispatch<$source, ()> for Daemon {
            fn event(
                state: &mut Self,
                _: &$source,
                event: $src::Event,
                _: &(),
                _: &Connection,
                _: &QueueHandle<Self>,
            ) {
                match event {
                    $src::Event::Send { mime_type, fd } => state.send(mime_type, fd),
                    $src::Event::Cancelled => state.cancelled = true,
                    _ => {}
                }
            }
        }
    };
}

selection_events!(
    Wlr, WlrDevice, wlr_device, WlrOffer, wlr_offer, WlrSource, wlr_source
);
selection_events!(
    Ext, ExtDevice, ext_device, ExtOffer, ext_offer, ExtSource, ext_source
);
